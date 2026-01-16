import os
import datetime
import arcpy

from common import ensure_dir, Timer, ensure_gdb, safe_fc_name, resolve_layer

arcpy.env.overwriteOutput = True


# ----------------------------
# Helpers
# ----------------------------
def repl_safe(s: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in s)[:40]


def normalize_expected(v):
    """
    Return a set of allowed values.
    Accepts:
      - int/float/str-number: 2
      - list/tuple/set: [1,2]
      - None: None (meaning: no rule)
    """
    if v is None:
        return None
    if isinstance(v, (list, tuple, set)):
        return set(v)
    return {v}


def expected_to_text(v) -> str:
    """
    Convert expected definition to a human-readable string.
    2 -> "2"
    [1,2] -> "1|2"
    """
    allowed = normalize_expected(v)
    if allowed is None:
        return ""
    # try stable sort for pretty output
    try:
        allowed_sorted = sorted(allowed, key=lambda x: (int(x), str(x)))
    except Exception:
        allowed_sorted = sorted([str(x) for x in allowed])
        return "|".join(allowed_sorted)
    return "|".join(str(x) for x in allowed_sorted)


def is_actual_valid(actual: int, expected_def) -> bool:
    """
    Membership check: actual must be one of allowed values.
    """
    allowed = normalize_expected(expected_def)
    if allowed is None:
        return True  # nothing to validate
    return actual in allowed


def ensure_field(fc: str, name: str, ftype: str, length: int = None):
    existing = {f.name.upper(): f for f in arcpy.ListFields(fc)}
    if name.upper() in existing:
        # Optional: if we changed LONG->TEXT in older datasets, we could recreate,
        # but for scratch temp FC we can just accept existing.
        return
    if ftype.upper() == "TEXT":
        arcpy.management.AddField(fc, name, "TEXT", field_length=length or 255)
    else:
        arcpy.management.AddField(fc, name, ftype)


# ----------------------------
# Main validator
# ----------------------------
def main(cfg: dict) -> dict:
    """
    Validator: secenje_tacaka
    - For each point layer:
      - SpatialJoin points to Merge (lines) with JOIN_ONE_TO_ONE to get Join_Count
      - Determine EXPECTED intersections (fixed EXPECTED or TIP_RULES mapping)
      - Mark VALID = 'VALID'/'INVALID'/'SKIP'
      - Export INVALID features to scratch.gdb
    Supports:
      - EXPECTED: 2 or [1,2]
      - TIP_RULES entries: 1 or [1,2]
    """

    t = Timer()
    validator = "secenje_tacaka"
    conf = cfg["SECENJE_TACAKA"]

    merge_layer = resolve_layer(cfg, conf["MERGE_LAYER"])
    layers = conf["LAYERS"]

    results_root = cfg.get("RESULTS_ROOT", "")
    out_dir = ensure_dir(os.path.join(results_root, validator)) if results_root else None

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    scratch_gdb = ensure_gdb(cfg.get("SCRATCH_GDB") or arcpy.env.scratchGDB, arcpy=arcpy)

    error_count_total = 0
    outputs = []

    for item in layers:
        raw_ref = item.get("PATH") or item.get("LAYER") or item.get("NAME")
        layer_path = resolve_layer(cfg, raw_ref)
        layer_name = item.get("NAME") or os.path.splitext(os.path.basename(layer_path))[0]

        if not arcpy.Exists(layer_path):
            # Could log missing layer in notes later if you want
            continue

        temp_intersect = os.path.join(scratch_gdb, f"temp_{repl_safe(layer_name)}_{ts}")
        out_err = os.path.join(scratch_gdb, f"{validator}_{safe_fc_name(layer_name, 35)}_errors_{ts}")

        # Spatial join to get Join_Count (number of intersecting lines)
        arcpy.analysis.SpatialJoin(
            target_features=layer_path,
            join_features=merge_layer,
            out_feature_class=temp_intersect,
            join_operation="JOIN_ONE_TO_ONE",
            join_type="KEEP_ALL",
            match_option="INTERSECT",
        )

        # Ensure helper fields
        ensure_field(temp_intersect, "VALID", "TEXT", length=10)
        # EXPECTED_COUNT must be TEXT to support "1|2"
        ensure_field(temp_intersect, "EXPECTED_COUNT", "TEXT", length=50)
        ensure_field(temp_intersect, "ACTUAL_COUNT", "LONG")

        tip_field = item.get("TIP_FIELD", "tip")
        tip_rules = item.get("TIP_RULES")  # dict tip -> expected (scalar or list)
        expected_fixed = item.get("EXPECTED")  # scalar or list

        # Cursor fields arrangement
        # If tip_rules: [tip_field, Join_Count, VALID, EXPECTED_COUNT, ACTUAL_COUNT]
        # else:        [Join_Count, VALID, EXPECTED_COUNT, ACTUAL_COUNT]
        if tip_rules:
            fields = [tip_field, "Join_Count", "VALID", "EXPECTED_COUNT", "ACTUAL_COUNT"]
        else:
            fields = ["Join_Count", "VALID", "EXPECTED_COUNT", "ACTUAL_COUNT"]

        with arcpy.da.UpdateCursor(temp_intersect, fields) as cur:
            for row in cur:
                if tip_rules:
                    tip_val = row[0]
                    actual = int(row[1])

                    exp_def = tip_rules.get(tip_val, None)

                    # If tip not in rules => SKIP (not evaluated)
                    if exp_def is None:
                        row[2] = "SKIP"
                        row[3] = ""          # expected text empty
                        row[4] = actual
                    else:
                        row[3] = expected_to_text(exp_def)
                        row[4] = actual
                        row[2] = "VALID" if is_actual_valid(actual, exp_def) else "INVALID"

                    cur.updateRow(row)

                else:
                    actual = int(row[0])

                    # If EXPECTED not provided => SKIP (or treat as VALID)
                    if expected_fixed is None:
                        row[1] = "SKIP"
                        row[2] = ""
                        row[3] = actual
                    else:
                        row[2] = expected_to_text(expected_fixed)  # "2" or "1|2"
                        row[3] = actual
                        row[1] = "VALID" if is_actual_valid(actual, expected_fixed) else "INVALID"

                    cur.updateRow(row)

        # Export INVALID only
        lyr = f"lyr_{repl_safe(layer_name)}_{ts}"
        arcpy.management.MakeFeatureLayer(temp_intersect, lyr, "VALID = 'INVALID'")
        cnt = int(arcpy.management.GetCount(lyr)[0])

        error_count_total += cnt
        if cnt > 0:
            arcpy.management.CopyFeatures(lyr, out_err)
            outputs.append(out_err)

            # Optional: also copy to RESULTS_ROOT folder as shapefile (if you really want)
            # But: shapefile field name limitations; GDB output is safer.
            # if out_dir:
            #     shp_out = os.path.join(out_dir, f"{safe_fc_name(layer_name, 40)}_errors_{ts}.shp")
            #     arcpy.management.CopyFeatures(lyr, shp_out)

        # Cleanup
        try:
            arcpy.management.Delete(lyr)
        except Exception:
            pass
        try:
            arcpy.management.Delete(temp_intersect)
        except Exception:
            pass

    return {
        "validator": validator,
        "status": "OK",
        "error_count": error_count_total,
        "output_path": ";".join(outputs),
        "inputs": f"merge={merge_layer}; layers={len(layers)}",
        "notes": "",
        "duration_s": t.seconds(),
    }

import os
import datetime
import arcpy
from common import ensure_dir, Timer, ensure_gdb, resolve_layer

arcpy.env.overwriteOutput = True

def main(cfg: dict) -> dict:
    """
    Check: duplicate IDs in a dataset. Exports duplicate features.
    """
    t = Timer()
    validator = "duplicate_ids"
    conf = cfg["DUPLICATE_IDS"]

    fc = resolve_layer(cfg, conf["FC"])
    id_field = conf["ID_FIELD"]

    results_root = cfg["RESULTS_ROOT"]
    out_dir = ensure_dir(os.path.join(results_root, validator))
    scratch_gdb = ensure_gdb(cfg.get("SCRATCH_GDB") or arcpy.env.scratchGDB, arcpy=arcpy)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_err = os.path.join(scratch_gdb, f"{validator}_errors_{ts}")

    # Build counts
    counts = {}
    with arcpy.da.SearchCursor(fc, [id_field]) as cur:
        for (v,) in cur:
            key = "" if v is None else str(v).strip()
            counts[key] = counts.get(key, 0) + 1

    dup_vals = [k for k,c in counts.items() if k != "" and c > 1]
    if not dup_vals:
        return {
            "validator": validator,
            "status": "OK",
            "error_count": 0,
            "output_path": "",
            "inputs": f"fc={fc}; id_field={id_field}",
            "notes": "",
            "duration_s": t.seconds(),
        }

    # Select duplicates
    lyr = "lyr_dups"
    arcpy.management.MakeFeatureLayer(fc, lyr)
    # Build safe SQL: split in chunks to avoid long IN
    where_parts = []
    for chunk in chunk_list(dup_vals, 999):
        vals = ",".join([sql_quote(fc, id_field, v) for v in chunk])
        where_parts.append(f"{arcpy.AddFieldDelimiters(fc, id_field)} IN ({vals})")
    where = " OR ".join(where_parts)
    arcpy.management.SelectLayerByAttribute(lyr, "NEW_SELECTION", where)

    cnt = int(arcpy.management.GetCount(lyr)[0])
    arcpy.management.CopyFeatures(lyr, out_err)

    try:
        arcpy.management.Delete(lyr)
    except Exception:
        pass

    return {
        "validator": validator,
        "status": "OK",
        "error_count": cnt,
        "output_path": out_err,
        "inputs": f"fc={fc}; id_field={id_field}",
        "notes": f"duplicate_distinct={len(dup_vals)}",
        "duration_s": t.seconds(),
    }

def chunk_list(lst, n):
    for i in range(0, len(lst), n):
        yield lst[i:i+n]

def sql_quote(fc, field, v):
    # For text fields, quote with single quotes; for numeric leave as is.
    f = [f for f in arcpy.ListFields(fc) if f.name.lower()==field.lower()][0]
    if f.type in ("Integer","SmallInteger","Single","Double"):
        return str(v)
    # escape single quotes
    s = str(v).replace("'", "''")
    return f"'{s}'"

import os
import datetime
import arcpy

from common import ensure_dir, Timer, safe_fc_name

arcpy.env.overwriteOutput = True


def _get_field(fc: str, field_name: str):
    for f in arcpy.ListFields(fc):
        if f.name.lower() == field_name.lower():
            return f
    return None


def _ensure_text_field(fc: str, field_name: str, length: int = 80) -> bool:
    """Return True if field exists after this call (created or already existed)."""
    if _get_field(fc, field_name) is None:
        arcpy.management.AddField(fc, field_name, "TEXT", field_length=length)
    return _get_field(fc, field_name) is not None


def _where_missing(fc: str, field_name: str) -> str:
    fld = _get_field(fc, field_name)
    if fld is None:
        return ""

    f_sql = arcpy.AddFieldDelimiters(fc, fld.name)

    if fld.type in ("String", "Guid"):
        return f"{f_sql} IS NULL OR TRIM({f_sql}) = ''"
    return f"{f_sql} IS NULL"


def _export_selection(in_fc: str, out_dir: str, out_name: str, where: str) -> tuple[str, int]:
    """Export selected features to shapefile. Returns (path, count)."""
    out_name = safe_fc_name(out_name) + ".shp"
    out_path = os.path.join(out_dir, out_name)

    lyr = "tmp_lyr_export"
    if arcpy.Exists(lyr):
        arcpy.management.Delete(lyr)

    arcpy.management.MakeFeatureLayer(in_fc, lyr)
    if where:
        arcpy.management.SelectLayerByAttribute(lyr, "NEW_SELECTION", where)

    cnt = int(arcpy.management.GetCount(lyr)[0])
    if cnt > 0:
        arcpy.conversion.FeatureClassToFeatureClass(lyr, out_dir, out_name)

    arcpy.management.Delete(lyr)
    return out_path, cnt


def _fill_from_pipes_rule(
    zatvaraci_fc: str,
    pipes_fc: str,
    node_id_field: str,
    pipe_id_field: str,
    pipe_unid_from: str,
    pipe_unid_to: str,
    snap_tol: str,
) -> dict:
    """
    If valve intersects 2 pipes A and B AND valve.ID == A.unid_to AND valve.ID == B.unid_from:
      uzvodno = A.pipe_id
      nizvodno = B.pipe_id
    """
    scratch_gdb = arcpy.env.scratchGDB
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    sj_out = os.path.join(scratch_gdb, f"sj_zat_pipes_{ts}")

    # 1-to-many join to get (valve, pipe) pairs
    arcpy.analysis.SpatialJoin(
        target_features=zatvaraci_fc,
        join_features=pipes_fc,
        out_feature_class=sj_out,
        join_operation="JOIN_ONE_TO_MANY",
        join_type="KEEP_ALL",
        match_option="INTERSECT",
        search_radius=snap_tol
    )

    # TARGET_FID = OID of valve feature
    pairs = {}
    sj_fields = ["TARGET_FID", pipe_id_field, pipe_unid_from, pipe_unid_to]
    with arcpy.da.SearchCursor(sj_out, sj_fields) as cur:
        for target_fid, pid, ufrom, uto in cur:
            if target_fid is None:
                continue
            pairs.setdefault(target_fid, []).append((pid, ufrom, uto))

    oid_field = arcpy.Describe(zatvaraci_fc).OIDFieldName

    processed = 0
    filled = 0
    not_two = 0
    ambiguous = 0

    with arcpy.da.UpdateCursor(zatvaraci_fc, [oid_field, node_id_field, "uzvodno", "nizvodno"]) as ucur:
        for oid, node_id, uzv, nizv in ucur:
            processed += 1
            pipes = pairs.get(oid, [])

            if len(pipes) != 2:
                not_two += 1
                continue

            node_id_s = "" if node_id is None else str(node_id)

            # A: node == unid_to, B: node == unid_from
            A = [p for p in pipes if (p[2] is not None and str(p[2]) == node_id_s)]
            B = [p for p in pipes if (p[1] is not None and str(p[1]) == node_id_s)]

            if len(A) == 1 and len(B) == 1 and A[0][0] is not None and B[0][0] is not None:
                ucur.updateRow((oid, node_id, str(A[0][0]), str(B[0][0])))
                filled += 1
            else:
                ambiguous += 1

    try:
        arcpy.management.Delete(sj_out)
    except Exception:
        pass

    return {
        "processed": processed,
        "filled": filled,
        "not_two_lines": not_two,
        "ambiguous": ambiguous,
    }


def main(cfg: dict) -> dict:
    t = Timer()
    validator = "nizvodno_uzvodno"
    conf = cfg["NIZVODNO_UZVODNO"]

    pumpe_fc = conf["PUMPE_FC"]
    zatvaraci_fc = conf["ZATVARACI_FC"]

    results_root = cfg["RESULTS_ROOT"]
    out_dir = ensure_dir(os.path.join(results_root, validator))
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    outputs = []
    notes = []
    error_count = 0

    # ----------------------------
    # PUMPE: 'nizvodno' must exist + filled
    # ----------------------------
    if _get_field(pumpe_fc, "nizvodno") is None:
        # schema error => export all
        out_path, cnt = _export_selection(
            pumpe_fc, out_dir, f"pumpe_missing_nizvodno_{ts}", where=""
        )
        if cnt > 0:
            outputs.append(out_path)
            error_count += cnt
        notes.append(f"Pumpe: missing field 'nizvodno' (exported all: {cnt}).")
    else:
        out_path, cnt = _export_selection(
            pumpe_fc, out_dir, f"pumpe_nizvodno_empty_{ts}", _where_missing(pumpe_fc, "nizvodno")
        )
        if cnt > 0:
            outputs.append(out_path)
            error_count += cnt
            notes.append(f"Pumpe: 'nizvodno' empty/NULL count: {cnt}.")

    # ----------------------------
    # ZATVARACI: ensure 'nizvodno' exists
    # ----------------------------
    if _get_field(zatvaraci_fc, "nizvodno") is None:
        out_path, cnt = _export_selection(
            zatvaraci_fc, out_dir, f"zatvaraci_missing_nizvodno_{ts}", where=""
        )
        if cnt > 0:
            outputs.append(out_path)
            error_count += cnt
        notes.append(f"Zatvaraci: missing field 'nizvodno' (exported all: {cnt}).")
    else:
        # If uzvodno missing: add + fill from pipes rule (also fills nizvodno)
        if _get_field(zatvaraci_fc, "uzvodno") is None:
            created_ok = _ensure_text_field(zatvaraci_fc, "uzvodno", length=80)
            if not created_ok:
                # cannot create => export all
                out_path, cnt = _export_selection(
                    zatvaraci_fc, out_dir, f"zatvaraci_cannot_add_uzvodno_{ts}", where=""
                )
                if cnt > 0:
                    outputs.append(out_path)
                    error_count += cnt
                notes.append(f"Zatvaraci: could not add field 'uzvodno' (exported all: {cnt}).")
            else:
                # Need extra inputs for the fill
                pipes_fc = conf["PIPES_FC"]
                node_id_field = conf.get("NODE_ID_FIELD", "ID")
                pipe_id_field = conf.get("PIPE_ID_FIELD", "ID")
                pipe_unid_from = conf.get("PIPE_UNID_FROM", "unid_from")
                pipe_unid_to = conf.get("PIPE_UNID_TO", "unid_to")
                snap_tol = conf.get("SNAP_TOL", "0.1 Meters")

                stats = _fill_from_pipes_rule(
                    zatvaraci_fc=zatvaraci_fc,
                    pipes_fc=pipes_fc,
                    node_id_field=node_id_field,
                    pipe_id_field=pipe_id_field,
                    pipe_unid_from=pipe_unid_from,
                    pipe_unid_to=pipe_unid_to,
                    snap_tol=snap_tol,
                )
                notes.append(
                    "Zatvaraci: 'uzvodno' was missing -> added and auto-filled. "
                    f"Filled: {stats['filled']}, not-two-lines: {stats['not_two_lines']}, ambiguous: {stats['ambiguous']}."
                )

        # Validate both fields now
        if _get_field(zatvaraci_fc, "uzvodno") is not None:
            where = f"({_where_missing(zatvaraci_fc, 'nizvodno')}) OR ({_where_missing(zatvaraci_fc, 'uzvodno')})"
            out_path, cnt = _export_selection(
                zatvaraci_fc, out_dir, f"zatvaraci_niz_uz_empty_{ts}", where
            )
            if cnt > 0:
                outputs.append(out_path)
                error_count += cnt
                notes.append(f"Zatvaraci: 'nizvodno'/'uzvodno' empty/NULL count: {cnt}.")

    status = "OK" if error_count == 0 else "ERROR"

    return {
        "validator": validator,
        "status": status,
        "error_count": error_count,
        "output_path": ";".join(outputs),                 # your runner expects a single string
        "inputs": f"Pumpe={pumpe_fc}; Zatvaraci={zatvaraci_fc}",
        "notes": " ".join(notes),
        "duration_s": t.elapsed(),
    }

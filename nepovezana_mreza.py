import os
import datetime
import arcpy
from common import ensure_dir, Timer, ensure_gdb, resolve_layer

arcpy.env.overwriteOutput = True

def main(cfg: dict) -> dict:
    t = Timer()
    validator = "nepovezana_mreza"
    conf = cfg["NEPOVEZANA_MREZA"]

    pipelines = resolve_layer(cfg, conf["PIPES_FC"])
    water_sources = resolve_layer(cfg, conf["WATER_SOURCES_FC"])
    snap_tolerance = conf.get("SNAP_TOL", "0.1 Meters")

    results_root = cfg["RESULTS_ROOT"]
    out_dir = ensure_dir(os.path.join(results_root, validator))
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    scratch_gdb = ensure_gdb(cfg.get("SCRATCH_GDB") or arcpy.env.scratchGDB, arcpy=arcpy)
    out_err = os.path.join(scratch_gdb, f"{validator}_errors_{ts}")
    endpoint_fc = os.path.join(scratch_gdb, f"Pipeline_Endpoints_{ts}")

    # --- work on scratch copy to avoid schema lock on source ---
    pipelines_src = pipelines
    pipelines = os.path.join(scratch_gdb, f"{validator}_pipes_{ts}")
    arcpy.management.CopyFeatures(pipelines_src, pipelines)

    # repair (optional / best-effort)
    if conf.get("REPAIR_GEOMETRY", False):
        arcpy.management.RepairGeometry(pipelines)

    # endpoints + snap
    arcpy.management.FeatureVerticesToPoints(pipelines, endpoint_fc, "BOTH_ENDS")
    snap_env = [[pipelines, "END", snap_tolerance]]
    arcpy.edit.Snap(endpoint_fc, snap_env)

    arcpy.management.MakeFeatureLayer(pipelines, "pipelines_layer")
    arcpy.management.MakeFeatureLayer(water_sources, "water_sources_layer")
    arcpy.management.SelectLayerByAttribute("pipelines_layer", "CLEAR_SELECTION")
    arcpy.management.SelectLayerByLocation("pipelines_layer", "INTERSECT", "water_sources_layer", selection_type="NEW_SELECTION")

    def selected_count(layer_name: str) -> int:
        desc = arcpy.Describe(layer_name)
        fidset = getattr(desc, "FIDSet", "")
        if not fidset:
            return 0
        return len(fidset.split(";"))

    prev_count = -1
    while prev_count != selected_count("pipelines_layer"):
        prev_count = selected_count("pipelines_layer")
        arcpy.management.SelectLayerByLocation("pipelines_layer", "BOUNDARY_TOUCHES", "pipelines_layer", selection_type="ADD_TO_SELECTION")
        arcpy.management.SelectLayerByLocation("pipelines_layer", "WITHIN_A_DISTANCE", "pipelines_layer", snap_tolerance, selection_type="ADD_TO_SELECTION")

    arcpy.management.SelectLayerByAttribute("pipelines_layer", "SWITCH_SELECTION")

    cnt = selected_count("pipelines_layer")
    if cnt:
        arcpy.management.CopyFeatures("pipelines_layer", out_err)
    else:
        out_err = ""

    for obj in ["pipelines_layer", "water_sources_layer", endpoint_fc, pipelines]:
        try:
            arcpy.management.Delete(obj)
        except Exception:
            pass

    try:
        arcpy.management.ClearWorkspaceCache()
    except Exception:
        pass

    return {
        "validator": validator,
        "status": "OK",
        "error_count": cnt,
        "output_path": out_err,
        "inputs": f"pipes={pipelines_src}; sources={water_sources}; tol={snap_tolerance}",
        "notes": "",
        "duration_s": t.seconds(),
    }

# Spatial Validator (ArcPy)

## What you get
- 6 validators with the SAME interface: `main(cfg) -> dict`
- `runner.py` that runs all validators and appends a single results CSV
- Each validator exports error features to a dedicated folder:
  `G:\Shared drives\02.PROJEKTI\2025_H323_DOO VIK HERCEG NOVI_FAZA 4\2)RADNI\5)VLADIMIR\PYTHON\VALIDATOR\rezultati\<validator_name>\...errors_YYYYMMDD_HHMMSS.shp`

## Results CSV schema
Columns:
run_id, timestamp, project, validator, status, error_count, output_path, inputs, notes, duration_s

## Run
1) Copy this folder somewhere on your machine (same environment where ArcGIS Pro / ArcPy works)
2) Edit `config_example.json` (paths + layer names)
3) Run:
   `python runner.py config_example.json`


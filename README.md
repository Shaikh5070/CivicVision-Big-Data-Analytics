# BDA_project — Kalaburagi Civic Issue Detection & Analytics

A cleaned, Windows-friendly version of **CivicVision** for your Big Data Analytics mini project. It supports a citizen report form, photo upload, map, Kalaburagi demonstration data, optional YOLO prediction, GPS/area-first repeated-issue suggestions, and Python/Spark analytics. The website brand still says CivicVision; the **project folder and ZIP are named `BDA_project`**.

## Quick start (Windows, Python 3.11)

1. Extract the ZIP to `Desktop\BDA_project`.
2. Open Command Prompt in that folder.
3. Run `py -3.11 -m venv .venv` once if you haven't created an environment here.
4. Start with `run_windows.bat` (or `.venv\Scripts\python.exe app.py`).
5. Visit **http://127.0.0.1:8000**.

The basic local dashboard uses Python's standard library and starts in **manual** reporting mode. You do not need a trained AI model to open it. Kalaburagi reports are simulated examples, not verified complaints.

## Keep your custom AI work (IMPORTANT)

**The uploaded ZIP did not contain your trained `civic_yolo.pt` weights or your locally downloaded/labeled 1,166-image dataset.** This clean package therefore **cannot use your trained custom model until you copy those files from your original Windows project**. Do not delete the old folder until you have preserved them.

To use your working custom pothole/garbage model:

1. From `Desktop\CivicVision_BigData`, copy `models\civic_yolo.pt` to `Desktop\BDA_project\models\civic_yolo.pt`.
2. If you want to continue training, copy your **entire** `training\dataset` directory (images and labels) into `Desktop\BDA_project\training\dataset`.
3. If you want to keep real submissions, copy your existing `data\civicvision.sqlite3` and `uploads` directory into the new project; do this **with the server stopped**. Doing so replaces the packaged demonstration database (you can reseed synthetic samples later). Optionally copy your previous `.env` after reviewing it for private values.
4. Create a `.env` with `copy .env.example .env` and change `DETECTION_MODE=manual` to `DETECTION_MODE=custom`.
5. Inside the **new** project, run `.venv\Scripts\python.exe -m pip install -r requirements-ai.txt` (needed in its new venv). Start with `run_windows.bat`.
6. Open `/api/model-status` and test **Analyze Image**. Low-confidence AI predictions need human review; the sewer category is still untrained.

If you want an already-installed environment, you may continue using the old project; don't move a `.venv` across folders because it can contain absolute paths.

## Location-only duplicate complaint review

- Compare **same issue category + city**, using GPS distance when coordinates exist; same normalized area is a fallback candidate if GPS is missing.
- Nearby GPS coordinates (0–25 m strong, 25–100 m possible) are only **candidate matches**, not proof of identical defects. Area-only matches are even weaker.
- Resolved reports and synthetic demo reports are excluded from real duplicate suggestions.
- A citizen can view a previous complaint and attach another photo as evidence, or create a separate incident for a different problem. The app never silently merges reports.
- **Landmarks are not required or used**. Photo similarity is not the primary matching rule.

## Where things are

| Path | Purpose |
| --- | --- |
| `app.py`, `storage.py`, `location_matching.py`, `detector.py` | Web server, records, GPS matching, optional AI |
| `static/` | Citizen and dashboard interface |
| `data/civicvision.sqlite3` | Bundled sample SQLite database (synthetic cases) |
| `data/kalaburagi_demo_reports.csv` | 180 simulated Kalaburagi reports |
| `data/kalaburagi_benchmark_10000.csv` | 10,000 simulated records for BDA comparisons |
| `analytics/` | Python baseline, PySpark, optional Kafka and MongoDB scripts |
| `training/` | YOLO training, dataset checks and image tests (no weights/images included) |
| `tests/` | Automated regression tests |

## Run project tests

```cmd
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Big Data Analytics experiments

The Python baseline works without extra packages:

```cmd
.venv\Scripts\python.exe analytics\python_job.py --input data\kalaburagi_benchmark_10000.csv
```

For Spark, install a compatible Java runtime and:

```cmd
.venv\Scripts\python.exe -m pip install -r requirements-bigdata.txt
.venv\Scripts\python.exe analytics\spark_job.py --input data\kalaburagi_benchmark_10000.csv
```

Spark, Kafka, and MongoDB components are **optional** and must be configured locally; the base web application does not need these services.

## Demo data and safety

- Kalaburagi place names are geographic context; incident locations, priorities and counts are **synthetic**, not actual city complaints. See `data/DATA_PROVENANCE.txt`.
- This is a local classroom prototype with **no production authentication**. Keep it on `127.0.0.1` and do not expose private photos publicly.
- Image-based sewer prediction is not reliable without suitable training data. Underground blockages cannot be diagnosed from street photos alone.

## Files removed from the uploaded archive

Deleted old `detector_backup.py`, YOLO-World and training-base checkpoint files (`yolov8s-worldv2.pt`, `yolo11n.pt`), one-off diagnostics, test photos, redundant update notes, and starter ZIP readmes. Checkpoints can be downloaded again if used for new training. No file named `models/civic_yolo.pt` was present in the upload, so it could not be bundled. The missing required app directories were restored from the earlier matching CivicVision release.

## Improved repeat-report check: location first, photo conflict second

The app **still matches unresolved reports by issue type, city, and GPS/area**.
It does not depend on landmarks and it does not merge nearby reports automatically.

**New secondary review feature:** When an uploaded image has *exactly the same
file bytes* as a photo associated with a different reported city/area or a GPS
point over 100 m away, the form shows an amber **photo/location review** warning.
This also appears in **All incidents**, in incident details, and as a separate
Analytics count. A reused photo does **not** prove an incident is false, and the
user can still submit a different issue after reviewing. Synthetic demo records
are excluded from this check; resolved real reports can still be shown as photo
reuse history. When either side lacks GPS, different area labels are review-only
text mismatches, *not* verified geographic distances.

The photo check uses Python's built-in SHA-256 and recognizes **identical files
with different filenames**, not resized, cropped, or re-encoded images. It also
checks photos added as evidence to other reports. No pretrained image similarity
model or new Python dependency is required.

### Installing the safe photo/location update

1. **Stop the running server** (`Ctrl+C`) and back up your full `BDA_project`
   folder (particularly `.env`, `data/civicvision.sqlite3`, `uploads/`, and
   `models/civic_yolo.pt`).
2. Extract **BDA_project_Photo_Location_Safe_Update.zip** **directly into**
   `C:\Users\hii\Desktop\BDA_project` and allow source files to be replaced.
   The safe ZIP contains no `.env`, database, model, or uploaded images.
3. Run `.venv\Scripts\python.exe -m unittest discover -s tests -v`.
4. Restart using `.venv\Scripts\python.exe app.py`, then refresh with `Ctrl+F5`.
   Startup automatically indexes existing uploaded photo bytes where the files
   still exist. It never deletes existing complaints.
5. Test by checking the same issue photo from **Gunj Road** and **Mijgori**:
   the secondary image warning should appear, even if the photos have different
   filenames. If two citizens upload **different** photos at the **same** GPS
   point, the original GPS-based suggestion should appear instead.

Keep this local-only. There is no authentication or claim that the demonstration
records represent actual Kalaburagi incidents.

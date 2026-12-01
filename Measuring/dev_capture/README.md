# MedLock Capture

A development tool for collecting labeled water-syringe photos with the station’s CSI camera. The Pi stores the originals and session progress. You operate the tool from your laptop and train in the existing Image Lab. This tool is separate from the patient UI and runs only when launched manually.

## Connect from your laptop

The examples assume the Pi repo is at `~/MedLock`, the station's virtual environment is already set up there, and SSH is enabled on the Pi. Replace `medlock@PI_HOST` with your Pi's login and hostname or IP address. Put both machines on the same network.

1. From the laptop's MedLock checkout, copy the development tool to the Pi. If the Pi already has this version of the repo, skip this step.

   ```sh
   scp -r Measuring/dev_capture medlock@PI_HOST:~/MedLock/Measuring/
   ```

2. Open an SSH tunnel from the laptop. Leave this terminal open during capture.

   ```sh
   ssh -o ExitOnForwardFailure=yes -L 127.0.0.1:8790:127.0.0.1:8790 medlock@PI_HOST
   ```

3. In that SSH session, start the collector. Use the station's configured rotation. `90` below is an example. Use the same dock and lighting as the measuring setup. Stop any process actively using the Pi camera before opening the collector.

   ```sh
   cd ~/MedLock/Measuring
   .venv/bin/python -m dev_capture --rotation 90
   ```

4. On the laptop, open [MedLock Capture](http://127.0.0.1:8790/). Set a session name, syringe ID, dock ID, planned fills and the number of fresh preparations per fill/air combination. Choose **Training** or **Held-out evaluation** before starting.

## Collect and train

- Make the prompted preparation with water, dock it and click **Capture photo**. Check that the barrel and any air are visible in the model crop, then select the observed label. Enter an independently measured reference fill if available. The planned fill and measured reference are stored separately.
- **Accept and save** completes a preparation when the label matches the prompt and the image passes the station's crop and focus checks. Make a fresh preparation for the next prompt. **Retake photo** makes a new draft and keeps the prior original as a superseded retake. **Save for review** keeps the frame in the export and leaves the preparation open for a redo. If the browser or server closes, reopen the session to continue.
- **Download session ZIP** exports original camera bytes and a manifest of completed and review photos. You can download partial progress and re-import a later export of the same session. The Pi saves sessions in `~/.local/share/medlock-capture` by default. Stop the server with Ctrl+C when finished.
- On the laptop, from `Measuring`, import a training ZIP into the same data folder Image Lab uses. Re-imports skip previously imported photos with matching labels and preparation IDs. If you launch the lab with a custom `--data` path, pass that same path here. The importer applies the recorded rotation before generating model crops and leaves the camera originals intact.

   ```sh
   .venv/bin/python -m dev_capture.import_bundle ~/Downloads/medlock-capture-SESSION_ID.zip
   ```

- Launch Image Lab and click **Train with new data**, or run `.venv/bin/python -m medlock_lab train`. Keep evaluation ZIPs separate for scoring after training. The training importer declines evaluation and replay bundles and skips photos saved for review.

## Laptop dry run

From `Measuring`, launch the same UI using the bundled sample photos.

```sh
.venv/bin/python -m dev_capture --rotation 0 --replay outputs/medlock-pilot-2026-10-21/images --data runtime/capture-replay
```

## Use the 370-trial study

Enter the syringe and dock IDs in **370-trial study**, then click **Start 370-trial study**. Start it once per Pi-camera data store. The app creates three 60-preparation training sessions, two 80-trial held-out test sessions, and one 30-trial edge-case session. The custom-session form is still available for other work.

- The five water fills are 0.5, 1.0, 1.5, 2.0, and 2.5 mL. Each training session calls for six no-air and six air preparations at each fill. Each test session calls for eight no-air and eight air preparations at each fill. Air prompts specify a small bubble below 0.10 mL, a near-threshold bubble from 0.10 to under 0.15 mL, or a larger bubble at or above 0.15 mL. The prompt is a target. Enter **Measured air** only when you have an independent reference.
- The order is shuffled once per session. The session buttons show what is left, and **Remaining by fill and condition** shows the detailed counts. Mark uncertain training frames **Save for review** to keep the trial open. If you already accepted the wrong training photo, **Send last photo to review** preserves its original and observation, then reopens that preparation. Any draft from the following preparation is retained as a superseded retake. Export a fresh ZIP before importing the corrected session.
- Collect the training sessions, import only their ZIPs, then train and freeze the model and threshold before scoring the held-out sessions. An independently measured reference can establish that air was present even when you cannot see it in a held-out image. The export preserves the observed label separately from the reference label. An unmeasured target is not evidence of a measured threshold.
- In held-out and edge-case sessions, **Record unable trial** advances the plan and keeps the reason and any available frame. It also works after a camera failure that produced no frame. Edge-case sessions allow you to save the photo even when the crop fails. The capture tool collects evidence. For station verdicts and measured performance, use the [bench-trial workflow](../../docs/BENCH_TRIALS.md).
- Study ZIP filenames show the split. The training importer rejects held-out and edge-case ZIPs. The manifest includes the randomized plan, measured references, and unable trials, including those with no image.

If you already have the collector on the Pi, stop the running collector, repeat the copy step above from your laptop, then restart it with the same rotation and data directory. Existing sessions remain available.

## Confirm prefills and soft focus

After capture, the water fill and observed air start with the prompt. Confirm them or edit them to match what you prepared and saw. Clear the water field if you did not verify the fill. **Measured air** starts blank. A label that differs from the planned condition can be saved for review with the corrected observation, leaving the scheduled preparation open.

If a training or held-out photo has a readable crop but triggers a soft-focus warning, check **I can read the crop** to accept it. The ZIP records the override. Image Lab keeps it for training imports, and held-out results flag it beside the photo prediction. The live station scores usable crops with soft focus and records the warning in the check log. For held-out frames with no usable crop, use **Record unable trial**.

## Back up captures before a Pi update

Choose **Download full backup** to save a consistent SQLite snapshot to your laptop. It includes exact original bytes, saved labels, session progress, review frames, superseded retakes and active drafts. The Pi data directory sits outside the source checkout. Copying updated source files leaves that directory in place, and the app applies additive database upgrades at startup.

For a Pi still running a collector without the backup button, run this from the laptop's MedLock checkout before copying new code. Replace the host with your Pi's SSH hostname or IP.

```sh
backup="$HOME/Downloads/medlock-capture-$(date +%Y%m%d-%H%M%S).sqlite3"
ssh -T medlock@PI_HOST python3 - < Measuring/dev_capture/backup.py > "$backup" &&
  sqlite3 -readonly "$backup" 'PRAGMA integrity_check;'
```

Proceed with the update after the command prints `ok`. Keep the snapshot on the laptop or another drive. Photos overwritten by an older collector's retake action predate this retention behavior.

To check a restore, put a copy of the snapshot in a new directory as `capture.sqlite3`, then start the collector with `--data /path/to/new-directory` and the session's original rotation. Use a separate port if the collector already runs on this host.

## Run the shorter held-out test

Once the model is frozen, choose **Open 60-trial held-out test** from the study panel. It creates one separate held-out session for the study's syringe and dock. The button resumes that same session on later visits. Existing sessions keep their progress.

At each of the five water fills the shorter test asks for six no-air preparations, two small bubbles, two near-threshold bubbles, and two larger bubbles. That gives 30 no-air and 30 bubble trials in all. Capture each fresh preparation, confirm the observed label, enter air volume only if independently measured, and record a failed check as **Unable**. Export this session's ZIP for separate scoring with the frozen model.

## Review held-out photos as you go

Start Capture with `--bundle /path/to/frozen/pi-bundle` to score saved held-out photos with that model. After saving a trial, open **Review held-out results**. The panel shows the planned preparation, actual label, saved photo and crop, predicted label, and air score. The score is the model's uncalibrated output. Use the same frozen bundle throughout the test.

The panel works after the first saved trial and follows the latest trial while open. Use **Previous**, **Next**, or the selector to revisit a result. A recorded **Unable** trial remains visible, including when there is no photo. Keep the held-out ZIP separate for independent scoring and reporting.

The running tally reports percent correct among saved trials with a reference label, missed air among visible-air trials, false flags among no-air trials, and all recorded Unable results. An Unable on reference-confirmed air counts as a miss. Trials without confirmed reference labels stay in the recorded and Unable counts where applicable.

**Demo pass rate** also accepts a no-air prediction on a confirmed visible bubble measuring under 0.10 mL. If the volume is blank, the Small bubble prompt is used as a proxy for size. Detecting a small bubble also passes. Unable fails trials with a confirmed reference.

**Bubble detection ≥ 0.10 mL** reports detections among trials with a recorded measured air volume of at least 0.10 mL. It excludes unmeasured and smaller bubbles. A qualifying Unable trial stays in the denominator. Overall accuracy continues to include all trials with a confirmed reference label.

const labelText = {air: "Visible air", no_air: "No visible air", unable: "Unable"};

export function heldOutResults(api) {
  const element = (id) => document.getElementById(id);
  const panel = element("heldout-results");
  const selector = element("result-trial");
  const previous = element("result-prev");
  const next = element("result-next");
  let session;
  let trials = [];
  let model;
  let cursor = 0;
  let listVersion = 0;
  let selectionVersion = 0;

  function message(id, text = "") {
    const target = element(id);
    target.textContent = text;
    target.hidden = !text;
  }

  async function showTrial(index) {
    const version = ++selectionVersion;
    cursor = index;
    const trial = trials[index];
    selector.value = String(index);
    previous.disabled = index === 0;
    next.disabled = index === trials.length - 1;
    const planned = trial.planned.condition_name ?? labelText[trial.planned.label];
    element("result-plan").textContent = `${trial.planned.fill_ml} mL · ${planned}`;
    element("result-actual").textContent = labelText[trial.reference_label] ?? "Unconfirmed";
    element("result-reference").textContent = trial.reference_air_ml !== null
      ? `Measured air: ${trial.reference_air_ml} mL`
      : trial.reference_label ? "Saved observation" : "No reference recorded";
    message("result-reason", trial.reason);
    message("result-focus-override", trial.focus_override ? "Soft focus was accepted for photo scoring." : "");
    element("result-images").hidden = !trial.photo_id;
    element("result-crop-frame").hidden = !trial.has_crop;
    const photo = `/api/sessions/${session.id}/photos/${trial.photo_id}`;
    if (trial.photo_id) element("result-photo").src = `${photo}/preview`;
    else element("result-photo").removeAttribute("src");
    if (trial.has_crop) element("result-crop").src = `${photo}/crop`;
    else element("result-crop").removeAttribute("src");
    element("result-score").textContent = "";
    element("result-prediction").textContent = "Scoring…";
    element("result-review").hidden = false;
    try {
      const {prediction} = await api(`/api/sessions/${session.id}/results/${trial.slot}`);
      if (version !== selectionVersion) return;
      element("result-prediction").textContent = prediction ? labelText[prediction.label] : "Model unavailable";
      if (prediction?.air_score != null) {
        element("result-score").textContent = `Air score ${prediction.air_score.toFixed(3)} · threshold ${model.threshold.toFixed(2)}`;
      }
    } catch (error) {
      if (version === selectionVersion) {
        element("result-prediction").textContent = "Scoring error";
        element("result-score").textContent = error.message;
      }
    }
  }

  async function refreshTally(version) {
    message("tally-status", "Updating tally…");
    try {
      const {tally} = await api(`/api/sessions/${session.id}/results/tally`);
      if (version !== listVersion) return;
      message("tally-status");
      if (!tally) return;
      element("tally-demo-rate").textContent = tally.demo_percent_passed === null
        ? "Pending" : `${tally.demo_percent_passed.toFixed(1)}%`;
      element("tally-demo-count").textContent = `${tally.demo_passed} of ${tally.reference_total} passed`;
      element("tally-accuracy").textContent = tally.percent_correct === null
        ? "Pending" : `${tally.percent_correct.toFixed(1)}%`;
      element("tally-correct").textContent = `${tally.correct} of ${tally.reference_total} correct`;
      const benchmark = tally.air_benchmark;
      element("tally-benchmark-label").textContent = `Bubble detection ≥ ${benchmark.threshold_ml.toFixed(2)} mL`;
      element("tally-benchmark-rate").textContent = benchmark.percent_detected === null
        ? "Pending" : `${benchmark.percent_detected.toFixed(1)}%`;
      element("tally-benchmark-count").textContent = benchmark.total
        ? `${benchmark.detected} of ${benchmark.total} measured bubbles detected`
        : "No measured bubbles at this size yet";
      element("tally-missed").textContent = `${tally.missed_air} of ${tally.reference_air}`;
      element("tally-missed-rate").textContent = tally.reference_air
        ? `${(100 * tally.missed_air / tally.reference_air).toFixed(1)}% of visible-air trials` : "";
      element("tally-false").textContent = `${tally.false_air} of ${tally.reference_no_air}`;
      element("tally-false-rate").textContent = tally.reference_no_air
        ? `${(100 * tally.false_air / tally.reference_no_air).toFixed(1)}% of no-air trials` : "";
      element("tally-unable").textContent = String(tally.unable);
      const unknown = tally.unconfirmed
        ? ` ${tally.unconfirmed} unconfirmed excluded from percent correct.` : "";
      element("tally-note").textContent = `${tally.recorded} recorded. The demo score allows missed small bubbles. It uses measured volume when available and the Small bubble prompt otherwise. Unable fails scored trials.${unknown}`;
      element("result-tally").hidden = false;
    } catch (error) {
      if (version === listVersion) message("tally-status", error.message);
    }
  }

  async function refresh() {
    const version = ++listVersion;
    if (!session?.completed) {
      message("result-status", "Save your first trial to see its result here.");
      return;
    }
    message("result-status", "Loading saved trials…");
    try {
      const response = await api(`/api/sessions/${session.id}/results`);
      if (version !== listVersion) return;
      ({trials, model} = response);
      if (trials.length === 0) {
        message("result-status", "Save your first trial to see its result here.");
        return;
      }
      selector.replaceChildren(...trials.map((trial, index) =>
        new Option(`Trial ${trial.slot + 1}${trial.reason ? " · Unable" : ""}`, String(index))));
      message("result-status");
      message("result-model", model
        ? `Frozen model ${model.version}. The air score is uncalibrated.`
        : "Start Capture with --bundle and the frozen Pi model to see predictions.");
      const latest = showTrial(trials.length - 1);
      if (model) await refreshTally(version);
      await latest;
    } catch (error) {
      if (version === listVersion) message("result-status", error.message);
    }
  }

  panel.addEventListener("toggle", () => {
    if (panel.open && session) refresh();
  });
  selector.addEventListener("change", () => showTrial(Number(selector.value)));
  previous.addEventListener("click", () => showTrial(cursor - 1));
  next.addEventListener("click", () => showTrial(cursor + 1));

  return (current) => {
    const evaluation = current?.split === "evaluate" ? current : null;
    const changed = session?.id !== evaluation?.id;
    const updated = session?.completed !== evaluation?.completed;
    session = evaluation;
    panel.hidden = !session;
    if (!changed && !updated) return;
    ++listVersion;
    ++selectionVersion;
    element("result-review").hidden = true;
    if (changed) element("result-tally").hidden = true;
    message("result-status");
    message("tally-status");
    if (session && panel.open) refresh();
  };
}

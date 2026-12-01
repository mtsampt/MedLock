import {heldOutResults} from "./heldout_results.js";

const byId = (id) => document.getElementById(id);
const setup = byId("setup");
const studySetup = byId("study-setup");
const unableForm = byId("unable");
const studySessions = byId("study-sessions");
const quickTest = byId("quick-test");
const names = {train: "Training", evaluate: "Held-out test", edge: "Edge cases"};
const picker = byId("sessions");
const collection = byId("collection");
const labelForm = byId("label");
const captureButton = byId("capture");
const acceptButton = byId("accept");
const reviewButton = byId("review");
const reopenLast = byId("reopen-last");
let current;
let study = [];
let activeSource;
let busy = false;

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(result.error || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return result;
}

const updateHeldOutResults = heldOutResults(api);

function announce(id, text = "") {
  const element = byId(id);
  element.textContent = text;
  element.hidden = !text;
}

function controls() {
  for (const button of [picker, byId("new-session"), setup.querySelector("button"),
    studySetup.querySelector("button"), unableForm.querySelector("button"), quickTest, ...studySessions.children]) {
    button.disabled = busy;
  }
  captureButton.disabled = busy || !current?.capture_matches;
  const pending = current?.pending;
  const {label, air, focusOverride} = labelForm.elements;
  const allowSoftFocus = pending?.focus_override_allowed && focusOverride.checked;
  const measuredTest = current?.study_slot && current.split === "evaluate" && air.value !== "";
  const labelMismatch = current?.split !== "edge" && Boolean(pending && label.value)
    && label.value !== current.next.label && !measuredTest;
  announce("label-mismatch", labelMismatch
    ? "This observation differs from the prompt. Save for review to keep it and leave this preparation open." : "");
  acceptButton.disabled = busy || (current?.split !== "edge" &&
    (!pending?.has_crop || (pending.messages.length > 0 && !allowSoftFocus) || labelMismatch));
  reviewButton.disabled = busy;
  reopenLast.disabled = busy || !current?.last_training_photo;
}

async function perform(message, action) {
  if (busy) return;
  busy = true;
  controls();
  announce("error");
  announce("status", message);
  try {
    await action();
    announce("status");
  } catch (error) {
    announce("status");
    announce("error", error.message);
    if (error.status === 409) {
      try {
        await refreshSessions(current?.id);
        if (current) show(await api(sessionPath()));
      } catch {
        // Keep the original error visible when the refresh also fails.
      }
    }
    picker.value = current?.id || "";
  } finally {
    busy = false;
    controls();
  }
}

function sessionPath(id = current.id) {
  return `/api/sessions/${id}`;
}

async function refreshSessions(selected = "") {
  const {sessions, study: studyState, rotation, source} = await api("/api/sessions");
  study = studyState;
  activeSource = source;
  byId("camera-mode").textContent = `${source === "replay" ? "Saved-photo replay" : "Raspberry Pi camera"} · ${rotation}° rotation`;
  picker.replaceChildren(new Option("Choose a session", ""));
  for (const split of Object.keys(names)) {
    const group = document.createElement("optgroup");
    group.label = names[split];
    for (const session of sessions.filter(session => session.split === split)) {
      const mode = session.source === "replay" ? " · Replay" : "";
      group.append(new Option(`${session.name}${mode} · ${session.created.slice(0, 10)}`, session.id));
    }
    if (group.children.length) picker.append(group);
  }
  renderStudy();
  picker.value = selected;
  return sessions;
}

function openSession(id) {
  return perform("Opening session…", async () => show(await api(sessionPath(id))));
}

function renderStudy() {
  studySetup.hidden = Boolean(study.length);
  studySessions.hidden = !study.length;
  quickTest.hidden = !study.length;
  byId("study-meter").hidden = !study.length;
  if (!study.length) return;
  const completed = study.reduce((sum, session) => sum + session.completed, 0);
  byId("study-progress").textContent = `${completed} of 370 recorded · ${370 - completed} remaining`;
  byId("study-meter").value = completed;
  studySessions.replaceChildren(...study.map(session => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.disabled = busy;
    if (session.id === current?.id) button.setAttribute("aria-current", "true");
    button.textContent = `${session.name} · ${session.total - session.completed} left`;
    button.addEventListener("click", () => openSession(session.id));
    return button;
  }));
}

function renderRemaining(session) {
  const rows = session.remaining.map(({fill_ml, condition, left, total}) => {
    const row = document.createElement("tr");
    for (const value of [`${fill_ml} mL`, condition, `${left} / ${total}`]) {
      const cell = row.insertCell();
      cell.textContent = value;
    }
    return row;
  });
  byId("remaining-rows").replaceChildren(...rows);
}

function show(session) {
  const previousTrial = current && `${current.id}:${current.next?.slot}`;
  const previousFrame = current?.pending?.id;
  current = session;
  updateHeldOutResults(session);
  setup.hidden = Boolean(session);
  collection.hidden = !session;
  picker.value = session?.id || "";
  if (session?.study_slot && session.source === activeSource) {
    study = study.map(entry => entry.id === session.id ? session : entry);
  }
  renderStudy();
  if (!session) return;
  localStorage.setItem("medlock-current-session", session.id);

  const {id, name, syringe, dock, split, source, rotation, next, pending, accepted, total, review, unable, completed} = session;
  const edge = split === "edge";
  byId("session-title").textContent = name;
  const use = names[split];
  byId("session-details").textContent = `${use} · ${syringe} · ${dock} · ${source === "replay" ? "Replay" : "Pi camera"} · ${rotation}°`;
  byId("session-progress").textContent = session.study_slot
    ? `${completed} of ${total} recorded · ${total - completed} left · ${unable} unable · ${review} for review`
    : `${accepted} of ${total} accepted · ${review} for review`;
  byId("progress").max = total;
  byId("progress").value = completed;
  reopenLast.hidden = !session.last_training_photo;
  byId("export").hidden = !(completed || review);
  byId("export").href = `${sessionPath()}/export`;

  const condition = next?.condition_name || (next?.label === "air" ? "Visible air" : "No visible air");
  byId("preparation").textContent = next ? `${next.fill_ml} mL water · ${condition}` : "Session complete";
  announce("trial-order", next ? `Preparation ${next.slot + 1} of ${total}` : "");
  renderRemaining(session);
  byId("unable-panel").hidden = !next || !session.study_slot || split === "train";
  if (previousTrial !== `${id}:${next?.slot}`) {
    unableForm.reset();
    byId("unable-panel").open = false;
  }
  byId("instructions").textContent = !next ? "Download the session to keep the original photos and labels."
    : !session.capture_matches ? "Restart the server with this session’s camera mode and rotation to capture."
    : pending ? (edge ? "Save the frame even if the crop failed." : "Check the frame and crop, then select the observed label.")
    : "Make a fresh preparation, dock it, and capture a photo.";
  announce("condition-detail", next?.instruction || "");
  captureButton.hidden = !next;
  captureButton.textContent = pending ? "Retake photo" : "Capture photo";
  byId("frame").hidden = !pending;
  const observed = byId("observed-air");
  observed.hidden = edge;
  observed.disabled = edge;
  byId("air-reference").hidden = !session.study_slot || edge;
  labelForm.elements.air.disabled = !session.study_slot || edge;
  acceptButton.textContent = edge ? "Save edge-case photo" : "Accept and save";
  const overrideAllowed = Boolean(pending?.focus_override_allowed);
  byId("focus-override").hidden = !overrideAllowed;
  labelForm.elements.focusOverride.disabled = !overrideAllowed;
  byId("prefill-note").hidden = edge;
  if (pending?.id !== previousFrame) {
    labelForm.reset();
    if (pending) {
      labelForm.elements.reference.value = next.fill_ml;
      if (!edge) labelForm.elements.label.value = next.label;
    }
  }
  if (pending) {
    const root = `${sessionPath()}/photos/${pending.id}`;
    byId("preview").src = `${root}/preview`;
    byId("crop").hidden = !pending.has_crop;
    if (pending.has_crop) byId("crop").src = `${root}/crop`;
    else byId("crop").removeAttribute("src");
    byId("no-crop").hidden = pending.has_crop;
    const messages = pending.messages.map((text) => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    });
    byId("warnings").replaceChildren(...messages);
    byId("warnings").hidden = !messages.length;
  }
}

byId("new-session").addEventListener("click", () => {
  announce("error");
  show(null);
  setup.elements.name.focus();
});

picker.addEventListener("change", () => perform("Opening session…", async () => {
  show(picker.value ? await api(sessionPath(picker.value)) : null);
}));

quickTest.addEventListener("click", () => perform("Opening the 60-trial held-out test…", async () => {
  const session = await api("/api/study/quick-test", {});
  await refreshSessions(session.id);
  show(session);
}));

studySetup.addEventListener("submit", (event) => {
  event.preventDefault();
  perform("Creating the study…", async () => {
    const {syringe, dock} = studySetup.elements;
    const session = await api("/api/study", {syringe: syringe.value, dock: dock.value});
    await refreshSessions(session.id);
    show(session);
  });
});

setup.addEventListener("submit", (event) => {
  event.preventDefault();
  perform("Creating session…", async () => {
    const fields = setup.elements;
    const fills = fields.fills.value.split(",").map((value) => value.trim() ? Number(value) : null);
    const session = await api("/api/sessions", {
      name: fields.name.value,
      syringe: fields.syringe.value,
      dock: fields.dock.value,
      split: fields.split.value,
      fills,
      repeats: fields.repeats.valueAsNumber,
    });
    await refreshSessions(session.id);
    show(session);
    fields.name.value = "";
  });
});

reopenLast.addEventListener("click", () => perform("Reopening the last preparation…", async () => {
  show(await api(`${sessionPath()}/reopen-last`, {photo: current.last_training_photo}));
}));

captureButton.addEventListener("click", () => perform("Taking photo…", async () => {
  show(await api(`${sessionPath()}/capture`, {
    slot: current.next.slot,
    previous: current.pending?.id ?? null,
  }));
}));

function save(label) {
  perform("Saving frame…", async () => {
    const {reference, air, focusOverride, label: observed} = labelForm.elements;
    if (!reference.reportValidity() || !air.reportValidity()) return;
    show(await api(`${sessionPath()}/label`, {
      photo: current.pending.id,
      label,
      reference_fill_ml: reference.value ? reference.valueAsNumber : null,
      reference_air_ml: !air.disabled && air.value ? air.valueAsNumber : null,
      focus_override: label !== "review" && !focusOverride.disabled && focusOverride.checked,
      observed_label: current.split !== "edge" && observed.value ? observed.value : null,
    }));
  });
}

labelForm.addEventListener("input", controls);
labelForm.addEventListener("submit", (event) => {
  event.preventDefault();
  save(current.split === "edge" ? "edge" : labelForm.elements.label.value);
});
unableForm.addEventListener("submit", (event) => {
  event.preventDefault();
  perform("Saving unable trial…", async () => {
    const {reason, reference, air} = unableForm.elements;
    show(await api(`${sessionPath()}/unable`, {
      slot: current.next.slot,
      photo: current.pending?.id ?? null,
      reason: reason.value,
      reference_fill_ml: reference.value ? reference.valueAsNumber : null,
      reference_air_ml: air.value ? air.valueAsNumber : null,
    }));
  });
});
reviewButton.addEventListener("click", () => save("review"));

perform("Loading sessions…", async () => {
  const sessions = await refreshSessions();
  const previous = localStorage.getItem("medlock-current-session");
  const resume = sessions.find(session => session.id === previous)
    || study.find(session => session.completed && session.completed < session.total)
    || study.find(session => session.completed < session.total) || sessions[0];
  if (resume) show(await api(sessionPath(resume.id)));
});

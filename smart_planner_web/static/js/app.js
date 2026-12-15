"use strict";

const tasks = JSON.parse(document.getElementById("tasks-data").textContent);
const taskById = new Map(tasks.map((task) => [Number(task.id), task]));
let googleStatus = JSON.parse(document.getElementById("google-status-data").textContent);
let aiStatus = JSON.parse(document.getElementById("ai-status-data").textContent);

const localNow = new Date();
const today = toIsoDate(localNow);

const formBackdrop = document.getElementById("form-backdrop");
const eventBackdrop = document.getElementById("event-backdrop");
const confirmBackdrop = document.getElementById("confirm-backdrop");
const integrationsBackdrop = document.getElementById("integrations-backdrop");
const taskForm = document.getElementById("task-form");
const eventForm = document.getElementById("event-form");
const confirmButton = document.getElementById("confirm-action");
const editConfirmButton = document.getElementById("edit-confirm-action");

let editingTaskId = null;
let editingEventId = null;
let activeFilter = "all";
let activeCategory = "all";
let activeWorkspaceView = "tasks";
let calendarMode = "week";
let calendarAnchorDate = new Date(localNow.getFullYear(), localNow.getMonth(), localNow.getDate());
let googleEventsCache = [];
let activeProposal = null;
let isEditingProposal = false;

function toIsoDate(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function addDays(d, days) {
  const next = new Date(d);
  next.setDate(next.getDate() + days);
  return next;
}

function computeEndTime(startTime, durationMin) {
  if (!startTime || !/^\d{2}:\d{2}$/.test(startTime)) return "";
  const [h, m] = startTime.split(":").map(Number);
  const total = (h * 60 + m + Number(durationMin || 30)) % 1440;
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

function computeDuration(startTime, endTime) {
  if (!startTime || !endTime) return 60;
  const [sh, sm] = startTime.split(":").map(Number);
  const [eh, em] = endTime.split(":").map(Number);
  let diff = (eh * 60 + em) - (sh * 60 + sm);
  if (diff <= 0) diff += 1440;
  return Math.max(5, Math.min(1440, diff));
}

function showToast(message, isError = false) {
  const toast = document.createElement("div");
  toast.className = `toast${isError ? " toast-error" : ""}`;
  toast.textContent = message;
  document.getElementById("toast-region").append(toast);
  window.setTimeout(() => toast.remove(), 4200);
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.error || "The request could not be completed.");
    error.errors = body.errors || null;
    throw error;
  }
  return body;
}

// ── Workspace Views ──────────────────────────────────────────────────────────

function switchWorkspaceView(viewName) {
  activeWorkspaceView = viewName;
  document.querySelectorAll(".workspace-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.view === viewName);
  });
  document.getElementById("view-tasks").hidden = viewName !== "tasks";
  document.getElementById("view-calendar").hidden = viewName !== "calendar";
  document.getElementById("view-ai").hidden = viewName !== "ai";
  if (viewName === "calendar") {
    loadAndRenderCalendar();
  }
}

document.querySelectorAll(".workspace-tab").forEach((tab) => {
  tab.addEventListener("click", () => switchWorkspaceView(tab.dataset.view));
});
document.getElementById("open-ai-tab").addEventListener("click", () => switchWorkspaceView("ai"));

// ── Task Form ────────────────────────────────────────────────────────────────

function clearFormErrors() {
  document.querySelectorAll("#task-form .field-error").forEach((item) => { item.textContent = ""; });
  taskForm.querySelectorAll("[aria-invalid='true']").forEach((item) => item.removeAttribute("aria-invalid"));
  document.getElementById("form-error").textContent = "";
}

function showFormErrors(errors) {
  clearFormErrors();
  for (const [field, message] of Object.entries(errors)) {
    const target = document.querySelector(`[data-error="${CSS.escape(field)}"]`);
    const input = taskForm.elements.namedItem(field);
    if (target) target.textContent = message;
    if (input && "setAttribute" in input) input.setAttribute("aria-invalid", "true");
    if (field === "form") document.getElementById("form-error").textContent = message;
  }
}

function openForm(task = null) {
  editingTaskId = task ? Number(task.id) : null;
  taskForm.reset();
  clearFormErrors();
  taskForm.elements.title.value = task ? task.title : "";
  taskForm.elements.start_date.value = task ? (task.start_date || task.task_date) : today;
  taskForm.elements.due_date.value = task ? (task.due_date || task.start_date || task.task_date) : today;
  taskForm.elements.start_time.value = task ? task.start_time : "09:00";
  taskForm.elements.duration.value = task ? task.duration : 30;
  taskForm.elements.priority.value = task ? task.priority : "medium";
  taskForm.elements.category.value = task ? (task.category || "General") : "General";
  taskForm.elements.status.value = task ? (task.status || (task.completed ? "completed" : "pending")) : "pending";
  taskForm.elements.reminder_minutes.value = task ? (task.reminder_minutes ?? 15) : 15;
  taskForm.elements.description.value = task ? (task.description || task.notes || "") : "";
  document.getElementById("form-heading").textContent = task ? "Edit task" : "Add a task";
  formBackdrop.hidden = false;
  taskForm.elements.title.focus();
}

function closeForm() {
  formBackdrop.hidden = true;
}

function formValues() {
  return {
    title: taskForm.elements.title.value.trim(),
    start_date: taskForm.elements.start_date.value,
    due_date: taskForm.elements.due_date.value || taskForm.elements.start_date.value,
    start_time: taskForm.elements.start_time.value,
    duration: Number(taskForm.elements.duration.value),
    priority: taskForm.elements.priority.value,
    category: taskForm.elements.category.value.trim() || "General",
    status: taskForm.elements.status.value,
    reminder_minutes: Number(taskForm.elements.reminder_minutes.value || 0),
    description: taskForm.elements.description.value.trim(),
  };
}

function validateTaskForm(data) {
  const errors = {};
  if (!data.title) errors.title = "Enter a task title.";
  else if (data.title.length > 160) errors.title = "Title must be 160 characters or fewer.";
  if (!data.start_date || Number.isNaN(Date.parse(`${data.start_date}T00:00:00`))) {
    errors.start_date = "Choose a valid start date.";
  }
  if (!data.due_date || Number.isNaN(Date.parse(`${data.due_date}T00:00:00`))) {
    errors.due_date = "Choose a valid due date.";
  } else if (data.start_date && data.due_date < data.start_date) {
    errors.due_date = "Due date cannot be earlier than start date.";
  }
  if (!data.start_time || !/^([01]\d|2[0-3]):[0-5]\d$/.test(data.start_time)) {
    errors.start_time = "Choose a valid start time.";
  }
  if (!Number.isInteger(data.duration) || data.duration < 5 || data.duration > 1440) {
    errors.duration = "Duration must be between 5 and 1440 minutes.";
  }
  if (!["high", "medium", "low"].includes(data.priority)) {
    errors.priority = "Choose high, medium, or low priority.";
  }
  if (data.description.length > 2000) errors.description = "Description must be 2000 characters or fewer.";
  showFormErrors(errors);
  return Object.keys(errors).length === 0;
}

// ── Clash Detection ──────────────────────────────────────────────────────────

function taskStartMs(item) {
  const d = item.start_date || item.date || item.task_date;
  return new Date(`${d}T${item.start_time}:00`).getTime();
}

function findClashesForItems(proposedItems, ignoreIds = new Set()) {
  const candidates = proposedItems.map((item) => ({
    ...item,
    duration: item.duration || computeDuration(item.start_time, item.end_time),
    __candidate: true,
  }));
  const schedule = tasks
    .filter((t) => !t.completed && !ignoreIds.has(Number(t.id)))
    .concat(candidates)
    .sort((a, b) => taskStartMs(a) - taskStartMs(b));

  const clashes = [];
  let active = null;
  let activeEnd = 0;
  for (const item of schedule) {
    const start = taskStartMs(item);
    const end = start + Number(item.duration) * 60000;
    if (active && start < activeEnd && (active.__candidate || item.__candidate)) {
      clashes.push(`${active.title} overlaps ${item.title}`);
    }
    if (!active || end > activeEnd || start >= activeEnd) {
      active = item;
      activeEnd = end;
    }
  }
  return clashes;
}

// ── Mandatory Confirmation System (Preview -> Confirm / Edit / Cancel) ───────

function renderPreviewCard(proposal) {
  const preview = document.getElementById("confirm-preview");
  preview.replaceChildren();

  if (proposal.summary) {
    const sum = document.createElement("p");
    sum.className = "preview-line";
    sum.innerHTML = `<strong>Summary:</strong> <span></span>`;
    sum.querySelector("span").textContent = proposal.summary;
    preview.append(sum);
  }

  for (const item of proposal.items || []) {
    const block = document.createElement("div");
    block.className = "preview-item";

    const title = document.createElement("p");
    title.className = "preview-title";
    title.textContent = item.title;
    block.append(title);

    const endTime = item.end_time || computeEndTime(item.start_time, item.duration);
    const lines = [
      ["Date", item.date || item.start_date],
      ["Start time", item.start_time],
      ["End time", endTime],
      ["Description", item.description || "No description"],
      ["Priority", item.priority || "medium"],
      ["Reminder settings", `${item.reminder_minutes ?? 15} minutes before`],
    ];
    if (item.category) lines.push(["Category", item.category]);
    if (item.due_date && item.due_date !== (item.date || item.start_date)) {
      lines.push(["Due date", item.due_date]);
    }
    if (item.target === "google_calendar" || proposal.actionType?.includes("calendar")) {
      lines.push(["Calendar target", "Google Calendar"]);
    }

    for (const [label, value] of lines) {
      const line = document.createElement("p");
      line.className = "preview-line";
      const strong = document.createElement("strong");
      strong.textContent = `${label}:`;
      const span = document.createElement("span");
      span.textContent = value || "—";
      line.append(strong, span);
      block.append(line);
    }
    preview.append(block);
  }
}

function renderInlineProposalEditor(proposal) {
  const editor = document.getElementById("confirm-editor");
  editor.replaceChildren();
  (proposal.items || []).forEach((item, index) => {
    const card = document.createElement("div");
    card.className = "editor-item-card";
    card.dataset.index = String(index);

    const header = document.createElement("div");
    header.className = "editor-item-header";
    header.textContent = proposal.items.length > 1 ? `Step ${index + 1}` : "Edit proposed details";
    card.append(header);

    const grid = document.createElement("div");
    grid.className = "form-grid";
    const endTime = item.end_time || computeEndTime(item.start_time, item.duration);
    grid.innerHTML = `
      <label class="field field-full"><span>Title</span><input data-field="title" type="text" maxlength="160"></label>
      <label class="field"><span>Date</span><input data-field="date" type="date"></label>
      <label class="field"><span>Priority</span>
        <select data-field="priority">
          <option value="high">High</option>
          <option value="medium">Medium</option>
          <option value="low">Low</option>
        </select>
      </label>
      <label class="field"><span>Start time</span><input data-field="start_time" type="time"></label>
      <label class="field"><span>End time</span><input data-field="end_time" type="time"></label>
      <label class="field"><span>Category</span><input data-field="category" type="text" maxlength="60"></label>
      <label class="field"><span>Reminder (min)</span><input data-field="reminder_minutes" type="number" min="0" max="40320"></label>
      <label class="field field-full"><span>Description</span><textarea data-field="description" rows="2"></textarea></label>
    `;
    grid.querySelector('[data-field="title"]').value = item.title || "";
    grid.querySelector('[data-field="date"]').value = item.date || item.start_date || today;
    grid.querySelector('[data-field="priority"]').value = item.priority || "medium";
    grid.querySelector('[data-field="start_time"]').value = item.start_time || "09:00";
    grid.querySelector('[data-field="end_time"]').value = endTime || "09:45";
    grid.querySelector('[data-field="category"]').value = item.category || "General";
    grid.querySelector('[data-field="reminder_minutes"]').value = item.reminder_minutes ?? 15;
    grid.querySelector('[data-field="description"]').value = item.description || "";
    card.append(grid);
    editor.append(card);
  });
}

function applyInlineEditsToProposal() {
  const editor = document.getElementById("confirm-editor");
  const cards = [...editor.querySelectorAll(".editor-item-card")];
  cards.forEach((card, idx) => {
    const item = activeProposal.items[idx];
    const title = card.querySelector('[data-field="title"]').value.trim();
    const dateVal = card.querySelector('[data-field="date"]').value;
    const priority = card.querySelector('[data-field="priority"]').value;
    const startTime = card.querySelector('[data-field="start_time"]').value;
    const endTime = card.querySelector('[data-field="end_time"]').value;
    const category = card.querySelector('[data-field="category"]').value.trim() || "General";
    const reminder = Number(card.querySelector('[data-field="reminder_minutes"]').value || 0);
    const description = card.querySelector('[data-field="description"]').value.trim();

    if (title) item.title = title;
    if (dateVal) {
      item.date = dateVal;
      item.start_date = dateVal;
      if (!item.due_date || item.due_date < dateVal) item.due_date = dateVal;
    }
    item.priority = priority;
    if (startTime) item.start_time = startTime;
    if (endTime) {
      item.end_time = endTime;
      item.duration = computeDuration(item.start_time, endTime);
    }
    item.category = category;
    item.reminder_minutes = Math.max(0, reminder);
    item.description = description;
  });

  if (activeProposal.checkClashes) {
    activeProposal.clashes = findClashesForItems(activeProposal.items, activeProposal.ignoreIds || new Set());
  }
}

function openConfirmation(proposal) {
  activeProposal = proposal;
  isEditingProposal = false;

  document.getElementById("confirm-eyebrow").textContent = proposal.eyebrow || "MANDATORY APPROVAL";
  document.getElementById("confirm-heading").textContent = proposal.heading || "Review proposed changes";
  document.getElementById("confirm-question").textContent = "Would you like me to proceed with these changes?";
  document.getElementById("confirm-description").textContent =
    proposal.description || "Nothing is saved or modified unless you select Confirm.";
  document.getElementById("confirm-error").textContent = "";

  const preview = document.getElementById("confirm-preview");
  const editor = document.getElementById("confirm-editor");
  preview.hidden = false;
  editor.hidden = true;
  renderPreviewCard(proposal);

  const clashes = proposal.clashes || [];
  const warning = document.getElementById("clash-warning");
  warning.hidden = clashes.length === 0;
  document.getElementById("clash-copy").textContent = clashes
    .map((c) => (typeof c === "string" ? c : `${c.first} overlaps ${c.second}`))
    .join("; ");

  editConfirmButton.hidden = proposal.allowEdit === false;
  editConfirmButton.textContent = "Edit";
  confirmButton.textContent = proposal.confirmText || "Confirm";

  confirmBackdrop.hidden = false;
  confirmButton.focus();
}

function closeConfirmation() {
  confirmBackdrop.hidden = true;
  activeProposal = null;
  isEditingProposal = false;
}

editConfirmButton.addEventListener("click", () => {
  if (!activeProposal) return;
  if (typeof activeProposal.onCustomEdit === "function") {
    const customEdit = activeProposal.onCustomEdit;
    closeConfirmation();
    customEdit();
    return;
  }
  const preview = document.getElementById("confirm-preview");
  const editor = document.getElementById("confirm-editor");
  if (!isEditingProposal) {
    isEditingProposal = true;
    preview.hidden = true;
    editor.hidden = false;
    renderInlineProposalEditor(activeProposal);
    editConfirmButton.textContent = "Back to preview";
    confirmButton.textContent = "Update Preview";
  } else {
    isEditingProposal = false;
    preview.hidden = false;
    editor.hidden = true;
    editConfirmButton.textContent = "Edit";
    confirmButton.textContent = activeProposal.confirmText || "Confirm";
  }
});

confirmButton.addEventListener("click", async () => {
  if (!activeProposal) return;
  if (isEditingProposal) {
    applyInlineEditsToProposal();
    isEditingProposal = false;
    document.getElementById("confirm-preview").hidden = false;
    document.getElementById("confirm-editor").hidden = true;
    renderPreviewCard(activeProposal);
    const clashes = activeProposal.clashes || [];
    document.getElementById("clash-warning").hidden = clashes.length === 0;
    document.getElementById("clash-copy").textContent = clashes
      .map((c) => (typeof c === "string" ? c : `${c.first} overlaps ${c.second}`))
      .join("; ");
    editConfirmButton.textContent = "Edit";
    confirmButton.textContent = activeProposal.confirmText || "Confirm";
    return;
  }

  confirmButton.disabled = true;
  document.getElementById("confirm-error").textContent = "";
  try {
    await activeProposal.onConfirm(activeProposal);
  } catch (error) {
    document.getElementById("confirm-error").textContent = error.message || "Operation failed.";
    showToast(error.message || "Operation failed.", true);
  } finally {
    confirmButton.disabled = false;
  }
});

document.querySelectorAll("[data-cancel-confirm]").forEach((btn) => {
  btn.addEventListener("click", closeConfirmation);
});
confirmBackdrop.addEventListener("click", (e) => {
  if (e.target === confirmBackdrop) closeConfirmation();
});

// ── Task Actions (All Gated by Confirmation) ───────────────────────────────

function prepareTaskConfirmation(mode, data, taskId = null) {
  const ignoreIds = taskId ? new Set([Number(taskId)]) : new Set();
  const item = {
    ...data,
    date: data.start_date,
    end_time: computeEndTime(data.start_time, data.duration),
    target: "task",
  };
  openConfirmation({
    eyebrow: "TASK CONFIRMATION",
    heading: mode === "edit" ? "Confirm task update" : "Confirm new task",
    actionType: mode === "edit" ? "edit_task" : "create_task",
    items: [item],
    checkClashes: true,
    ignoreIds,
    clashes: findClashesForItems([item], ignoreIds),
    confirmText: "Confirm",
    onCustomEdit: () => {
      formBackdrop.hidden = false;
    },
    onConfirm: async (proposal) => {
      const finalItem = proposal.items[0];
      const url = mode === "edit" ? `/tasks/${taskId}` : "/tasks";
      const method = mode === "edit" ? "PUT" : "POST";
      const res = await requestJson(url, {
        method,
        body: JSON.stringify({ ...finalItem, confirmed: true }),
      });
      closeForm();
      closeConfirmation();
      showToast(res.message || (mode === "edit" ? "Task updated." : "Task added."));
      window.setTimeout(() => window.location.reload(), 650);
    },
  });
}

taskForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = formValues();
  if (validateTaskForm(data)) {
    prepareTaskConfirmation(editingTaskId ? "edit" : "add", data, editingTaskId);
  }
});

document.getElementById("add-task").addEventListener("click", () => openForm());
document.getElementById("empty-add").addEventListener("click", () => openForm());
document.querySelectorAll("[data-close-form]").forEach((btn) => btn.addEventListener("click", closeForm));
formBackdrop.addEventListener("click", (e) => { if (e.target === formBackdrop) closeForm(); });

document.getElementById("task-list").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const card = button.closest(".task-card");
  if (!card) return;
  const task = taskById.get(Number(card.dataset.taskId));
  if (!task) return;

  if (button.classList.contains("action-edit")) {
    openForm(task);
  } else if (button.classList.contains("action-reschedule")) {
    openConfirmation({
      eyebrow: "RESCHEDULE TASK",
      heading: `Reschedule "${task.title}"`,
      actionType: "reschedule_task",
      items: [{ ...task, date: task.start_date, target: "task" }],
      checkClashes: true,
      ignoreIds: new Set([Number(task.id)]),
      clashes: [],
      description: "Select Edit to pick a new date or time, then Confirm to reschedule.",
      onConfirm: async (proposal) => {
        const updated = proposal.items[0];
        const res = await requestJson(`/tasks/${task.id}/reschedule`, {
          method: "POST",
          body: JSON.stringify({
            confirmed: true,
            start_date: updated.date || updated.start_date,
            due_date: updated.due_date,
            start_time: updated.start_time,
            duration: updated.duration,
          }),
        });
        closeConfirmation();
        showToast(res.message || "Task rescheduled.");
        window.setTimeout(() => window.location.reload(), 650);
      },
    });
  } else if (button.classList.contains("action-complete")) {
    openConfirmation({
      eyebrow: "COMPLETE TASK",
      heading: "Mark task as completed?",
      items: [{ ...task, date: task.start_date }],
      allowEdit: false,
      description: "This will move the task to your completed list.",
      onConfirm: async () => {
        const res = await requestJson(`/tasks/${task.id}/complete`, {
          method: "POST",
          body: JSON.stringify({ confirmed: true }),
        });
        closeConfirmation();
        showToast(res.message || "Task marked complete.");
        window.setTimeout(() => window.location.reload(), 650);
      },
    });
  } else if (button.classList.contains("action-delete")) {
    openConfirmation({
      eyebrow: "DELETE TASK",
      heading: "Delete this task?",
      items: [{ ...task, date: task.start_date }],
      allowEdit: false,
      description: "This task will be permanently deleted from your planner.",
      onConfirm: async () => {
        const res = await requestJson(`/tasks/${task.id}`, {
          method: "DELETE",
          body: JSON.stringify({ confirmed: true }),
        });
        closeConfirmation();
        showToast(res.message || "Task deleted.");
        window.setTimeout(() => window.location.reload(), 650);
      },
    });
  } else if (button.classList.contains("action-sync-gcal")) {
    openConfirmation({
      eyebrow: "GOOGLE CALENDAR SYNC",
      heading: task.google_event_id ? "Update Google Calendar event" : "Sync task to Google Calendar",
      actionType: "sync_calendar",
      items: [{ ...task, date: task.start_date, target: "google_calendar" }],
      description: googleStatus.connected
        ? "Confirm to create or update this event in your connected Google Calendar."
        : "Google Calendar is currently not connected. Confirming will check connection and report status.",
      onConfirm: async (proposal) => {
        const item = proposal.items[0];
        const res = await requestJson(`/tasks/${task.id}/sync-calendar`, {
          method: "POST",
          body: JSON.stringify({
            confirmed: true,
            title: item.title,
            date: item.date || item.start_date,
            start_time: item.start_time,
            end_time: item.end_time || computeEndTime(item.start_time, item.duration),
            description: item.description,
            priority: item.priority,
            reminder_minutes: item.reminder_minutes,
          }),
        });
        closeConfirmation();
        showToast(res.message || "Synchronized with Google Calendar.");
        window.setTimeout(() => window.location.reload(), 650);
      },
    });
  } else if (button.classList.contains("action-export")) {
    openExportPreview([task], `/export/${task.id}?confirmed=1`, "Export .ics calendar file");
  }
});

function openExportPreview(selectedTasks, url, heading) {
  if (!selectedTasks.length) {
    showToast("There are no pending tasks to export.", true);
    return;
  }
  openConfirmation({
    eyebrow: "ICALENDAR EXPORT",
    heading,
    items: selectedTasks.map((t) => ({ ...t, date: t.start_date })),
    allowEdit: false,
    description: "Confirm to download an .ics calendar file with reminders.",
    onConfirm: async () => {
      closeConfirmation();
      window.location.assign(url);
      showToast("Your .ics calendar file is ready.");
    },
  });
}

document.getElementById("export-all").addEventListener("click", () => {
  openExportPreview(tasks.filter((t) => !t.completed), "/export/all?confirmed=1", "Export all pending tasks (.ics)");
});

// ── Google Calendar Event Modal ──────────────────────────────────────────────

function openEventForm(evt = null) {
  editingEventId = evt ? evt.id : null;
  eventForm.reset();
  document.querySelectorAll("[data-event-error]").forEach((el) => { el.textContent = ""; });
  document.getElementById("event-form-error").textContent = "";
  eventForm.elements.title.value = evt ? evt.title : "";
  eventForm.elements.date.value = evt ? evt.date : toIsoDate(calendarAnchorDate);
  eventForm.elements.start_time.value = evt ? evt.start_time : "10:00";
  eventForm.elements.end_time.value = evt ? evt.end_time : "11:00";
  eventForm.elements.priority.value = evt ? (evt.priority || "medium") : "medium";
  eventForm.elements.reminder_minutes.value = evt ? (evt.reminder_minutes ?? 15) : 15;
  eventForm.elements.description.value = evt ? (evt.description || "") : "";
  document.getElementById("event-heading").textContent = evt ? "Edit Google Calendar event" : "New Google Calendar event";
  eventBackdrop.hidden = false;
  eventForm.elements.title.focus();
}

function closeEventForm() {
  eventBackdrop.hidden = true;
}

document.getElementById("add-calendar-event").addEventListener("click", () => openEventForm());
document.getElementById("cal-new-event").addEventListener("click", () => openEventForm());
document.querySelectorAll("[data-close-event]").forEach((btn) => btn.addEventListener("click", closeEventForm));
eventBackdrop.addEventListener("click", (e) => { if (e.target === eventBackdrop) closeEventForm(); });

eventForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = {
    title: eventForm.elements.title.value.trim(),
    date: eventForm.elements.date.value,
    start_time: eventForm.elements.start_time.value,
    end_time: eventForm.elements.end_time.value,
    priority: eventForm.elements.priority.value,
    reminder_minutes: Number(eventForm.elements.reminder_minutes.value || 0),
    description: eventForm.elements.description.value.trim(),
    target: "google_calendar",
  };
  const errors = {};
  if (!data.title) errors.title = "Enter an event title.";
  if (!data.date) errors.date = "Choose a valid date.";
  if (!data.start_time) errors.start_time = "Choose a start time.";
  if (!data.end_time) errors.end_time = "Choose an end time.";
  document.querySelectorAll("[data-event-error]").forEach((el) => { el.textContent = ""; });
  for (const [k, v] of Object.entries(errors)) {
    const el = document.querySelector(`[data-event-error="${k}"]`);
    if (el) el.textContent = v;
  }
  if (Object.keys(errors).length) return;

  const mode = editingEventId ? "edit" : "create";
  openConfirmation({
    eyebrow: "GOOGLE CALENDAR EVENT",
    heading: mode === "edit" ? "Confirm calendar event update" : "Confirm new calendar event",
    actionType: mode === "edit" ? "update_calendar_event" : "create_calendar_event",
    items: [data],
    checkClashes: true,
    clashes: findClashesForItems([data]),
    onCustomEdit: () => { eventBackdrop.hidden = false; },
    onConfirm: async (proposal) => {
      const finalEvt = proposal.items[0];
      const url = mode === "edit" ? `/calendar/events/${encodeURIComponent(editingEventId)}` : "/calendar/events";
      const method = mode === "edit" ? "PUT" : "POST";
      const res = await requestJson(url, {
        method,
        body: JSON.stringify({ ...finalEvt, confirmed: true }),
      });
      closeEventForm();
      closeConfirmation();
      showToast(res.message || "Google Calendar updated.");
      if (activeWorkspaceView === "calendar") loadAndRenderCalendar();
    },
  });
});

// ── AI Assistant Proposal Workflow ───────────────────────────────────────────

document.querySelectorAll("[data-ai-preset]").forEach((chip) => {
  chip.addEventListener("click", () => {
    document.getElementById("ai-prompt").value = chip.dataset.prompt;
    const preset = chip.dataset.aiPreset;
    if (preset === "project") document.getElementById("ai-mode").value = "project_plan";
    else if (preset === "event") document.getElementById("ai-mode").value = "calendar_event";
    else if (preset === "reschedule") document.getElementById("ai-mode").value = "reschedule";
    else document.getElementById("ai-mode").value = "auto";
    document.getElementById("ai-prompt").focus();
  });
});

document.getElementById("ai-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const prompt = document.getElementById("ai-prompt").value.trim();
  const errEl = document.getElementById("ai-error");
  errEl.textContent = "";
  if (!prompt) {
    errEl.textContent = "Enter a request or project goal for the AI assistant.";
    return;
  }

  const submitBtn = document.getElementById("ai-submit");
  submitBtn.disabled = true;
  try {
    const res = await requestJson("/ai/propose", {
      method: "POST",
      body: JSON.stringify({
        prompt,
        mode: document.getElementById("ai-mode").value,
        category: document.getElementById("ai-category").value.trim(),
        start_date: document.getElementById("ai-start-date").value,
        due_date: document.getElementById("ai-due-date").value,
      }),
    });
    const proposal = res.proposal;
    if (proposal.warning) showToast(proposal.warning);

    openConfirmation({
      eyebrow: `AI PROPOSAL (${proposal.provider.toUpperCase()})`,
      heading: "Review AI-generated plan",
      summary: proposal.summary,
      actionType: proposal.action_type,
      items: proposal.items,
      clashes: proposal.clashes || [],
      checkClashes: true,
      onConfirm: async (confirmedProposal) => {
        const type = confirmedProposal.actionType;
        const items = confirmedProposal.items;
        let result;
        if (type === "create_tasks_batch") {
          result = await requestJson("/tasks/batch", {
            method: "POST",
            body: JSON.stringify({ confirmed: true, tasks: items }),
          });
        } else if (type === "create_task") {
          result = await requestJson("/tasks", {
            method: "POST",
            body: JSON.stringify({ confirmed: true, ...items[0] }),
          });
        } else if (type === "reschedule_task") {
          result = await requestJson("/tasks/reschedule-batch", {
            method: "POST",
            body: JSON.stringify({ confirmed: true, tasks: items }),
          });
        } else if (type === "complete_task" && items[0]?.task_id) {
          result = await requestJson(`/tasks/${items[0].task_id}/complete`, {
            method: "POST",
            body: JSON.stringify({ confirmed: true }),
          });
        } else if (type === "delete_task" && items[0]?.task_id) {
          result = await requestJson(`/tasks/${items[0].task_id}`, {
            method: "DELETE",
            body: JSON.stringify({ confirmed: true }),
          });
        } else if (type === "create_calendar_event") {
          result = await requestJson("/calendar/events", {
            method: "POST",
            body: JSON.stringify({ confirmed: true, ...items[0] }),
          });
        } else {
          result = await requestJson("/tasks/batch", {
            method: "POST",
            body: JSON.stringify({ confirmed: true, tasks: items }),
          });
        }
        closeConfirmation();
        showToast(result.message || "Proposal applied successfully.");
        window.setTimeout(() => window.location.reload(), 650);
      },
    });
  } catch (error) {
    errEl.textContent = error.message || "Could not generate AI proposal.";
  } finally {
    submitBtn.disabled = false;
  }
});

// ── Smart Calendar (Day / Week / Month + Google Events) ──────────────────────

function getCalendarRange() {
  const anchor = new Date(calendarAnchorDate);
  if (calendarMode === "day") {
    const iso = toIsoDate(anchor);
    return { start: iso, end: iso, label: anchor.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" }) };
  }
  if (calendarMode === "week") {
    const dayIdx = (anchor.getDay() + 6) % 7; // Monday = 0
    const startDt = addDays(anchor, -dayIdx);
    const endDt = addDays(startDt, 6);
    return {
      start: toIsoDate(startDt),
      end: toIsoDate(endDt),
      startDt,
      label: `${startDt.toLocaleDateString(undefined, { month: "short", day: "numeric" })} – ${endDt.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" })}`,
    };
  }
  const firstOfMonth = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const lastOfMonth = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0);
  const padStart = (firstOfMonth.getDay() + 6) % 7;
  const gridStart = addDays(firstOfMonth, -padStart);
  const gridEnd = addDays(gridStart, 41);
  return {
    start: toIsoDate(gridStart),
    end: toIsoDate(gridEnd),
    gridStart,
    monthIndex: anchor.getMonth(),
    label: anchor.toLocaleDateString(undefined, { month: "long", year: "numeric" }),
  };
}

function getCombinedScheduleItems() {
  const localItems = tasks.map((t) => ({
    id: t.id,
    title: t.title,
    date: t.start_date || t.task_date,
    start_time: t.start_time,
    end_time: t.end_time || computeEndTime(t.start_time, t.duration),
    priority: t.priority,
    description: t.description || t.notes || "",
    reminder_minutes: t.reminder_minutes ?? 15,
    completed: t.completed,
    source: "task",
    raw: t,
  }));
  const gcalItems = googleEventsCache.map((e) => ({ ...e, source: "google", raw: e }));
  return localItems
    .concat(gcalItems)
    .sort((a, b) => `${a.date} ${a.start_time}`.localeCompare(`${b.date} ${b.start_time}`));
}

function handleScheduleItemClick(item) {
  if (item.source === "task") {
    openForm(item.raw);
    return;
  }
  openConfirmation({
    eyebrow: "GOOGLE CALENDAR EVENT",
    heading: item.title,
    items: [item.raw],
    confirmText: "Delete event",
    description: "Choose Edit to update/reschedule this Google Calendar event, or Confirm to delete it.",
    onCustomEdit: () => openEventForm(item.raw),
    onConfirm: async () => {
      const res = await requestJson(`/calendar/events/${encodeURIComponent(item.id)}`, {
        method: "DELETE",
        body: JSON.stringify({ confirmed: true }),
      });
      closeConfirmation();
      showToast(res.message || "Google Calendar event deleted.");
      loadAndRenderCalendar();
    },
  });
}

function makeCalChip(item) {
  const chip = document.createElement("button");
  chip.type = "button";
  chip.className = `cal-chip priority-${item.priority || "medium"}${item.source === "google" ? " source-google" : ""}`;
  chip.innerHTML = `<span class="cal-chip-time"></span><span class="cal-chip-title"></span>`;
  chip.querySelector(".cal-chip-time").textContent = `${item.start_time}–${item.end_time}${item.source === "google" ? " · GCal" : ""}`;
  chip.querySelector(".cal-chip-title").textContent = item.title;
  chip.addEventListener("click", () => handleScheduleItemClick(item));
  return chip;
}

function renderCalendarGrid() {
  const range = getCalendarRange();
  document.getElementById("calendar-range-label").textContent = range.label;
  const container = document.getElementById("calendar-grid-container");
  container.replaceChildren();
  const items = getCombinedScheduleItems();

  if (calendarMode === "day") {
    const dayItems = items.filter((i) => i.date === range.start);
    const list = document.createElement("div");
    list.className = "cal-day-list";
    if (!dayItems.length) {
      list.innerHTML = `<p class="section-note">No tasks or calendar events scheduled for ${range.start}.</p>`;
    } else {
      dayItems.forEach((item) => list.append(makeCalChip(item)));
    }
    container.append(list);
  } else if (calendarMode === "week") {
    const grid = document.createElement("div");
    grid.className = "cal-week-grid";
    for (let i = 0; i < 7; i += 1) {
      const d = addDays(range.startDt, i);
      const iso = toIsoDate(d);
      const col = document.createElement("div");
      col.className = `cal-week-col${iso === today ? " is-today" : ""}`;
      col.innerHTML = `<div class="cal-col-header"><span>${d.toLocaleDateString(undefined, { weekday: "short" })}</span><span>${d.getDate()}</span></div>`;
      const body = document.createElement("div");
      body.className = "cal-col-body";
      items.filter((x) => x.date === iso).forEach((x) => body.append(makeCalChip(x)));
      col.append(body);
      grid.append(col);
    }
    container.append(grid);
  } else {
    const grid = document.createElement("div");
    grid.className = "cal-month-grid";
    ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].forEach((name) => {
      const h = document.createElement("div");
      h.className = "cal-month-head";
      h.textContent = name;
      grid.append(h);
    });
    for (let i = 0; i < 42; i += 1) {
      const d = addDays(range.gridStart, i);
      const iso = toIsoDate(d);
      const cell = document.createElement("div");
      cell.className = `cal-month-cell${d.getMonth() !== range.monthIndex ? " is-outside" : ""}${iso === today ? " is-today" : ""}`;
      cell.innerHTML = `<div class="cal-cell-num">${d.getDate()}</div>`;
      items.filter((x) => x.date === iso).slice(0, 3).forEach((x) => cell.append(makeCalChip(x)));
      grid.append(cell);
    }
    container.append(grid);
  }

  // Upcoming events sidebar
  const upcomingEl = document.getElementById("upcoming-events-list");
  upcomingEl.replaceChildren();
  const upcoming = items.filter((i) => !i.completed && i.date >= today).slice(0, 8);
  if (!upcoming.length) {
    upcomingEl.innerHTML = `<p class="section-note">No upcoming tasks or events.</p>`;
  } else {
    upcoming.forEach((item) => {
      const card = document.createElement("div");
      card.className = "upcoming-item";
      card.innerHTML = `<div class="upcoming-item-title"></div><div class="upcoming-item-meta"></div>`;
      card.querySelector(".upcoming-item-title").textContent = item.title;
      card.querySelector(".upcoming-item-meta").textContent = `${item.date} · ${item.start_time}–${item.end_time} (${item.source === "google" ? "Google Calendar" : item.priority})`;
      card.addEventListener("click", () => handleScheduleItemClick(item));
      upcomingEl.append(card);
    });
  }
}

async function loadAndRenderCalendar() {
  const range = getCalendarRange();
  renderCalendarGrid();
  try {
    const res = await requestJson(`/calendar/events?start=${encodeURIComponent(range.start)}&end=${encodeURIComponent(range.end)}`);
    googleStatus = res.status;
    googleEventsCache = res.events || [];
    renderCalendarGrid();
  } catch (err) {
    showToast(err.message, true);
  }
}

document.querySelectorAll("[data-cal-mode]").forEach((btn) => {
  btn.addEventListener("click", () => {
    calendarMode = btn.dataset.calMode;
    document.querySelectorAll("[data-cal-mode]").forEach((b) => b.classList.toggle("active", b === btn));
    loadAndRenderCalendar();
  });
});
document.getElementById("cal-prev").addEventListener("click", () => {
  if (calendarMode === "day") calendarAnchorDate = addDays(calendarAnchorDate, -1);
  else if (calendarMode === "week") calendarAnchorDate = addDays(calendarAnchorDate, -7);
  else calendarAnchorDate = new Date(calendarAnchorDate.getFullYear(), calendarAnchorDate.getMonth() - 1, 1);
  loadAndRenderCalendar();
});
document.getElementById("cal-next").addEventListener("click", () => {
  if (calendarMode === "day") calendarAnchorDate = addDays(calendarAnchorDate, 1);
  else if (calendarMode === "week") calendarAnchorDate = addDays(calendarAnchorDate, 7);
  else calendarAnchorDate = new Date(calendarAnchorDate.getFullYear(), calendarAnchorDate.getMonth() + 1, 1);
  loadAndRenderCalendar();
});
document.getElementById("cal-today").addEventListener("click", () => {
  calendarAnchorDate = new Date(localNow.getFullYear(), localNow.getMonth(), localNow.getDate());
  loadAndRenderCalendar();
});

// ── Filters, Search, Theme & Integrations ────────────────────────────────────

function updateVisibleTasks() {
  const query = document.getElementById("task-search").value.trim().toLowerCase();
  const cards = [...document.querySelectorAll(".task-card")];
  let visibleCount = 0;
  for (const card of cards) {
    const task = taskById.get(Number(card.dataset.taskId));
    const matchesText = !query || `${task.title} ${task.description || ""} ${task.category || ""}`.toLowerCase().includes(query);
    const matchesCat = activeCategory === "all" || (task.category || "General") === activeCategory;
    const completed = Boolean(task.completed);
    const due = task.due_date || task.start_date || task.task_date;
    const matchesFilter = activeFilter === "all"
      || (activeFilter === "today" && !completed && task.start_date === today)
      || (activeFilter === "overdue" && !completed && due < today)
      || (activeFilter === "pending" && task.status === "pending")
      || (activeFilter === "in_progress" && task.status === "in_progress")
      || (activeFilter === "done" && completed);
    card.hidden = !(matchesText && matchesCat && matchesFilter);
    if (!card.hidden) visibleCount += 1;
  }
  const empty = document.getElementById("empty-state");
  if (cards.length === 0 || visibleCount === 0) {
    empty.hidden = false;
    const noTasks = cards.length === 0;
    document.getElementById("empty-title").textContent = noTasks ? "A little space to start" : "No tasks found";
    document.getElementById("empty-copy").textContent = noTasks
      ? "Add a task or ask the AI Assistant to build a step-by-step plan."
      : "Try another search, project category, or filter.";
    document.getElementById("empty-add").hidden = !noTasks;
  } else {
    empty.hidden = true;
  }
}

document.getElementById("task-search").addEventListener("input", updateVisibleTasks);
document.getElementById("category-filter").addEventListener("change", (e) => {
  activeCategory = e.target.value;
  updateVisibleTasks();
});
document.querySelectorAll(".filter-tab[data-filter]").forEach((tab) => {
  tab.addEventListener("click", () => {
    activeFilter = tab.dataset.filter;
    document.querySelectorAll(".filter-tab[data-filter]").forEach((t) => t.classList.toggle("active", t === tab));
    updateVisibleTasks();
  });
});

// Integrations Modal
document.getElementById("open-integrations").addEventListener("click", () => {
  integrationsBackdrop.hidden = false;
});
document.querySelectorAll("[data-close-integrations]").forEach((btn) => {
  btn.addEventListener("click", () => { integrationsBackdrop.hidden = true; });
});
integrationsBackdrop.addEventListener("click", (e) => {
  if (e.target === integrationsBackdrop) integrationsBackdrop.hidden = true;
});

document.getElementById("google-creds-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  try {
    const res = await requestJson("/integrations/google-credentials", {
      method: "POST",
      body: JSON.stringify({
        client_id: form.elements.client_id.value.trim(),
        client_secret: form.elements.client_secret.value.trim(),
      }),
    });
    document.getElementById("google-status-copy").textContent = res.status.message;
    showToast(res.message);
  } catch (err) {
    showToast(err.message, true);
  }
});

document.getElementById("google-disconnect-btn").addEventListener("click", async () => {
  try {
    const res = await requestJson("/auth/google/disconnect", { method: "POST", body: "{}" });
    showToast(res.message);
    window.setTimeout(() => window.location.reload(), 650);
  } catch (err) {
    showToast(err.message, true);
  }
});

document.getElementById("ai-config-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  try {
    const res = await requestJson("/integrations/ai-config", {
      method: "POST",
      body: JSON.stringify({
        gemini_api_key: form.elements.gemini_api_key.value.trim(),
        model: form.elements.model.value.trim(),
      }),
    });
    aiStatus = res.status;
    document.getElementById("ai-provider-badge").textContent = aiStatus.model;
    showToast(res.message);
  } catch (err) {
    showToast(err.message, true);
  }
});

// Desktop Alerts
document.getElementById("enable-browser-alerts")?.addEventListener("click", async () => {
  if (!("Notification" in window)) {
    showToast("Desktop notifications are not supported in this browser.", true);
    return;
  }
  const perm = await Notification.requestPermission();
  if (perm === "granted") {
    showToast("Desktop deadline reminders enabled.");
    new Notification("Smart Planner Reminders Active", {
      body: "You will receive alerts for upcoming task deadlines and scheduled events.",
    });
  } else {
    showToast("Notification permission was not granted.", true);
  }
});

// Theme Toggle
const themeToggle = document.getElementById("theme-toggle");
themeToggle.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme !== "dark";
  if (dark) document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
  localStorage.setItem("smart-planner-theme", dark ? "dark" : "light");
  document.getElementById("theme-icon").textContent = dark ? "☀" : "☾";
  themeToggle.querySelector(".theme-label").textContent = dark ? "Light mode" : "Dark mode";
});
if (document.documentElement.dataset.theme === "dark") {
  document.getElementById("theme-icon").textContent = "☀";
  themeToggle.querySelector(".theme-label").textContent = "Light mode";
}

// Keyboard Shortcuts
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (!confirmBackdrop.hidden) closeConfirmation();
    else if (!formBackdrop.hidden) closeForm();
    else if (!eventBackdrop.hidden) closeEventForm();
    else if (!integrationsBackdrop.hidden) integrationsBackdrop.hidden = true;
  }
  if (event.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    event.preventDefault();
    if (activeWorkspaceView !== "tasks") switchWorkspaceView("tasks");
    document.getElementById("task-search").focus();
  }
});

// OAuth Redirect Feedback
const params = new URLSearchParams(window.location.search);
if (params.get("google_connected") === "1") {
  showToast("Google Calendar connected successfully!");
  window.history.replaceState({}, "", "/");
} else if (params.get("google_error")) {
  showToast(`Google Calendar connection failed: ${params.get("google_error")}`, true);
  window.history.replaceState({}, "", "/");
}

updateVisibleTasks();

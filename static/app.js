"use strict";

const $ = (selector) => document.querySelector(selector);
const login = $("#login");
const grid = $("#grid");
const transfer = $("#transfer");
const viewer = $("#viewer");
const photos = [];
let nickname = $("#profile span").textContent;
let loading = false;
let initialized = false;
let revision;
let version;
let sending = false;
let queue = [];
let current;
let toastTimer;

function notify(message) {
  $("#toast").textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").textContent = ""), 4500);
}

async function request(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(),
    options.body instanceof File ? 120000 : 15000,
  );
  try {
    const response = await fetch(path, {
      ...options,
      signal: controller.signal,
    });
    if (response.status === 401) location.reload();
    if (!response.ok) throw new Error(String(response.status));
    if (response.status !== 204) return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

function post(path, data) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Album": "1" },
    body: JSON.stringify(data),
  });
}

async function start() {
  const token = location.hash.slice(1);
  if (token) {
    try {
      await post("/api/invite", { token });
      history.replaceState(null, "", "/");
      login.hidden = false;
    } catch (error) {
      $("#intro").textContent =
        error.message === "403"
          ? "Invitation invalide. Scannez le QR code du mariage."
          : "Connexion impossible. Rechargez la page pour réessayer.";
      $("#welcome").hidden = false;
      return;
    }
  } else if (document.body.dataset.invited !== "yes") {
    $("#intro").textContent =
      "Scannez le QR code du mariage pour accéder à l’album.";
    return;
  }
  if (nickname) showAlbum();
}

login.onsubmit = async (event) => {
  event.preventDefault();
  const value = $("#nickname").value.trim();
  const error = $(".error");
  if (!value) {
    error.textContent = "Indiquez un pseudo pour continuer.";
    $("#nickname").focus();
    return;
  }
  $("form button").disabled = true;
  error.textContent = "";
  try {
    const guest = await post("/api/guest", { nickname: value });
    nickname = guest.nickname;
    showAlbum();
    $("#addPhotos").focus();
  } catch (failure) {
    error.textContent =
      failure.message === "403"
        ? "Scannez de nouveau le QR code du mariage."
        : "Impossible de rejoindre l’album. Vérifiez votre connexion et réessayez.";
  } finally {
    $("form button").disabled = false;
  }
};

function showAlbum() {
  document.body.classList.add("joined");
  $("#profile span").textContent = nickname;
  $("#welcome").hidden = true;
  $("#profile").hidden = $("#album").hidden = false;
  refresh();
}

$("#profile").onclick = () => {
  document.body.classList.remove("joined");
  $("#profile").hidden = $("#album").hidden = true;
  $("#welcome").hidden = false;
  $("#nickname").value = nickname;
  $("#nickname").select();
};

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.querySelector(".close").onclick = () => dialog.close();
  dialog.onclick = (event) => {
    if (event.target !== dialog || sending) return;
    const rect = dialog.getBoundingClientRect();
    if (
      event.clientX < rect.left ||
      event.clientX > rect.right ||
      event.clientY < rect.top ||
      event.clientY > rect.bottom
    )
      dialog.close();
  };
}

let challenges = [];
let preset = "";
function chooseFiles(id = "") {
  preset = id;
  $("#files").click();
}

function populateChallenges(select, value) {
  select.replaceChildren(new Option("Sans défi", ""));
  for (const [index, challenge] of challenges.entries())
    select.add(new Option(`${index + 1}. ${challenge.label}`, challenge.id));
  if (value && challenges.some((challenge) => challenge.id === value))
    select.value = value;
  select.hidden = challenges.length === 0;
}

function showChallenges(list) {
  const sameOptions =
    list.length === challenges.length &&
    list.every(
      ({ id, label }, i) =>
        id === challenges[i].id && label === challenges[i].label,
    );
  if (sameOptions && list.every(({ done }, i) => done === challenges[i].done))
    return;
  challenges = list;
  // The file picker can open before the first successful album response.
  if (!sameOptions && !sending) {
    for (const { select, done } of queue) {
      if (!done) populateChallenges(select, select.value);
    }
  }
  $("#challenges").hidden = !list.length;
  $("#score").textContent =
    list.filter((entry) => entry.done).length + " / " + list.length;
  $("#checklist").replaceChildren(
    ...list.map(({ id, label, done }, index) => {
      const button = document.createElement("button");
      button.textContent = label;
      button.classList.toggle("done", done);
      button.setAttribute(
        "aria-label",
        `Défi ${index + 1} : ${label}` +
          (done ? ", relevé" : ", à relever") +
          " — ajouter une photo",
      );
      button.onclick = () => chooseFiles(id);
      return button;
    }),
  );
}

function addPhoto(photo, newest) {
  const button = document.createElement("button");
  const img = new Image();
  img.loading = "lazy";
  img.alt = "";
  img.src = "/api/photos/" + photo.id + "/thumb";
  button.append(img, photo.nickname);
  if (photo.challenge_label) {
    const tag = document.createElement("span");
    tag.textContent = photo.challenge_label;
    button.append(tag);
  }
  button.setAttribute("aria-label", "Ouvrir la photo de " + button.textContent);
  button.onclick = () => {
    viewer.showModal();
    display(photo);
  };
  if (newest) {
    photos.unshift(photo);
    grid.prepend(button);
  } else {
    photos.push(photo);
    grid.append(button);
  }
}

async function refresh(older = false) {
  if (loading || document.hidden || $("#album").hidden) return;
  loading = true;
  $("#more").disabled = true;
  try {
    const newest = initialized && !older;
    const query = !initialized
      ? ""
      : newest
        ? `?after=${photos[0]?.id || 0}&version=${version}`
        : "?before=" + photos.at(-1).id;
    const page = await request("/api/photos" + query);
    $("#live").textContent = "En direct";
    $("#live").classList.add("online");
    if (!page) return;
    if (initialized && revision !== page.revision) {
      if (viewer.open) viewer.close();
      photos.length = 0;
      grid.replaceChildren();
      initialized = false;
      $("#more").hidden = true;
      setTimeout(refresh, 0);
      return;
    }
    revision = page.revision;
    version = page.version;
    showChallenges(page.challenges);
    for (const photo of page.items) addPhoto(photo, newest);
    if (!newest) $("#more").hidden = !page.more;
    else if (page.more) setTimeout(refresh, 150);
    initialized = true;
    $("#empty").hidden = photos.length > 0;
    if (viewer.open) updateArrows();
  } catch {
    $("#live").textContent = "Reconnexion…";
    $("#live").classList.remove("online");
  } finally {
    loading = false;
    $("#more").disabled = false;
  }
}

$("#more").onclick = () => refresh(true);
setInterval(refresh, 5000);
document.addEventListener("visibilitychange", () => refresh());

function updateArrows() {
  $("#previous").hidden = current === photos[0];
  $("#next").hidden = current === photos.at(-1);
}

function display(photo) {
  if (!photo) return;
  current = photo;
  $("#large").alt = "Photo de " + photo.nickname;
  $("#large").src = $("#download").href = "/api/photos/" + photo.id + "/full";
  $("#download").download = "mariage-" + photo.id + ".jpg";
  const time = new Date(photo.created_at * 1000).toLocaleTimeString("fr-FR", {
    hour: "2-digit",
    minute: "2-digit",
  });
  $("#byline").textContent = [photo.nickname, photo.challenge_label, time]
    .filter(Boolean)
    .join(" · ");
  updateArrows();
}

const step = (direction) =>
  display(photos[photos.indexOf(current) + direction]);
$("#previous").onclick = () => step(-1);
$("#next").onclick = () => step(1);
viewer.onclose = () => $("#large").removeAttribute("src");
viewer.onkeydown = (event) => {
  if (event.key === "ArrowRight") step(1);
  if (event.key === "ArrowLeft") step(-1);
};
let touch;
viewer.ontouchstart = (event) => {
  touch = event.touches.length === 1 ? event.touches[0].clientX : null;
};
viewer.ontouchend = (event) => {
  if (touch === null) return;
  const delta = touch - event.changedTouches[0].clientX;
  if (Math.abs(delta) > 60) step(Math.sign(delta));
};

$("#replace").onclick = $("#addPhotos").onclick = () => chooseFiles();
function clearQueue() {
  for (const item of queue) {
    if (item.url) URL.revokeObjectURL(item.url);
  }
  queue = [];
  $("#selection").replaceChildren();
}
transfer.oncancel = (event) => {
  if (sending) event.preventDefault();
};
transfer.onclose = clearQueue;

// getRandomValues is also available on a local Wi-Fi HTTP origin.
function uploadId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}

$("#files").onchange = (event) => {
  const files = Array.from(event.target.files);
  event.target.value = "";
  if (!files.length) return;
  if (files.length > 12) {
    const message = "Choisissez 12 photos maximum par envoi.";
    if (transfer.open) $("#progress").textContent = message;
    else notify(message);
    return;
  }
  clearQueue();
  $("#author").textContent = nickname;
  for (const file of files) {
    const tile = document.createElement("div");
    const status = document.createElement("span");
    const img = new Image();
    const valid = file.size > 0 && file.size <= 20 * 1024 ** 2;
    const url = valid ? URL.createObjectURL(file) : null;
    img.alt = file.name;
    if (valid) img.src = url;
    else status.textContent = file.size ? "Plus de 20 Mo" : "Fichier vide";
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Défi de la photo " + (queue.length + 1));
    populateChallenges(select, preset);
    select.disabled = !valid;
    tile.append(img, select, status);
    $("#selection").append(tile);
    queue.push({
      file,
      url,
      status,
      select,
      id: uploadId(),
      valid,
      done: false,
    });
  }
  $("#progress").textContent =
    "20 Mo par photo · JPEG, PNG, WebP, HEIC ou AVIF";
  $("#send").textContent = "Partager";
  $("#send").disabled = !queue.some((item) => item.valid);
  if (!transfer.open) transfer.showModal();
};

$("#send").onclick = async () => {
  sending = true;
  $("#send").disabled =
    $("#files").disabled =
    $("#transfer .close").disabled =
      true;
  $("#replace").hidden = true;
  for (const item of queue) item.select.disabled = true;
  for (const [i, item] of queue.entries()) {
    if (!item.valid || item.done) continue;
    $("#progress").textContent =
      "Envoi de la photo " + (i + 1) + " sur " + queue.length + "…";
    item.status.textContent = "En cours…";
    try {
      await request("/api/photos", {
        method: "POST",
        headers: {
          "X-Album": "1",
          "X-Upload-Id": item.id,
          "X-Challenge": item.select.value,
        },
        body: item.file,
      });
      item.done = true;
      item.status.textContent = "Partagée";
    } catch (error) {
      const messages = {
        400: "Défi inconnu. Choisissez un autre défi.",
        410: "Photo supprimée par l’administration",
        413: "Plus de 20 Mo",
        415: "Image non prise en charge",
        429: "Réessayez dans une minute",
        507: "Album plein",
      };
      item.status.textContent = messages[error.message] || "Échec de l’envoi";
      if (["410", "413", "415"].includes(error.message)) item.valid = false;
    }
  }
  for (const item of queue) {
    item.select.disabled = item.done || !item.valid;
    if (!item.select.disabled)
      populateChallenges(item.select, item.select.value);
  }
  sending = false;
  $("#files").disabled =
    $("#transfer .close").disabled =
    $("#replace").hidden =
      false;
  const total = queue.filter((item) => item.done).length;
  refresh();
  if (total === queue.length) {
    transfer.close();
    notify(
      total === 1
        ? "Photo ajoutée à l’album !"
        : total + " photos ajoutées à l’album !",
    );
  } else {
    $("#progress").textContent = total + " / " + queue.length + " dans l’album";
    $("#send").textContent = "Réessayer";
    $("#send").disabled = !queue.some((item) => item.valid && !item.done);
  }
};

window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
start();

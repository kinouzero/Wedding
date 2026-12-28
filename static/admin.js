"use strict";

const $ = (selector) => document.querySelector(selector);
const form = $("#authenticate");
const panel = $("#manage");

async function api(endpoint, data) {
  const response = await fetch(
    "/admin/" + endpoint,
    data
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Album": "1" },
          body: JSON.stringify(data),
        }
      : {},
  );
  if (response.status === 401 && !form) location.reload();
  if (!response.ok) throw new Error(String(response.status));
  if (response.status !== 204) return response.json();
}

if (form) {
  form.onsubmit = async (event) => {
    event.preventDefault();
    $("form button").disabled = true;
    try {
      await api("login", { password: $("#password").value });
      location.reload();
    } catch (error) {
      $(".error").textContent =
        error.message === "429"
          ? "Trop de tentatives. Réessayez dans une minute."
          : error.message === "401"
            ? "Mot de passe incorrect."
            : "Connexion impossible. Réessayez.";
      $("#password").select();
      $("form button").disabled = false;
    }
  };
}

if ($("#logout")) {
  $("#logout").onclick = async () => {
    try {
      await api("logout", {});
      location.replace("/admin");
    } catch {
      ($("#message") || $(".error")).textContent =
        "Déconnexion impossible. Réessayez.";
    }
  };
}

if ($("#code")) {
  const button = $("#print");
  const code = $("#code");
  function ready() {
    button.disabled = !code.naturalWidth;
    if (button.disabled)
      $(".error").textContent =
        "Impossible de charger le QR code. Reconnectez-vous.";
  }
  code.onload = code.onerror = ready;
  if (code.complete) ready();
  button.onclick = () => window.print();
}

if (panel) {
  const message = $("#message");
  const download = $("#download");
  const progress = $("#export");
  download.onclick = async (event) => {
    event.preventDefault();
    if (!progress.hidden) return;
    progress.hidden = false;
    download.setAttribute("aria-disabled", "true");
    message.textContent = "";
    try {
      let endpoint = "export";
      while (true) {
        const status = await api(endpoint, {});
        if (status.url) {
          const link = document.createElement("a");
          link.href = status.url;
          link.download = "album-mariage.zip";
          link.click();
          break;
        }
        endpoint = "export?poll=1";
        $("#zip-progress").value = status.progress;
        $("#export span").textContent = status.progress + " %";
        await new Promise((resolve) => setTimeout(resolve, 750));
      }
    } catch (error) {
      message.textContent =
        error.message === "409"
          ? "Un téléchargement est déjà en cours."
          : "Préparation impossible. Réessayez.";
    } finally {
      progress.hidden = true;
      download.removeAttribute("aria-disabled");
    }
  };

  const library = $("#library");
  const selected = new Set();
  const limit = Number(panel.dataset.limit);
  const confirm = $("#confirm");
  let pending = [];
  let cursor;
  let revision;

  function updateSelection() {
    $("#remove").disabled = selected.size === 0;
    $("#remove").textContent = selected.size
      ? "Supprimer (" + selected.size + ")"
      : "Supprimer la sélection";
    $("#selectAll").textContent = selected.size
      ? "Désélectionner"
      : "Sélectionner les photos affichées";
    for (const input of library.querySelectorAll("input")) {
      input.checked = selected.has(Number(input.value));
      input.disabled = selected.size >= limit && !input.checked;
    }
  }

  $("#selectAll").onclick = () => {
    if (selected.size) selected.clear();
    else {
      for (const input of library.querySelectorAll("input")) {
        if (selected.size >= limit) {
          message.textContent =
            "Sélection limitée aux " + limit + " premières photos.";
          break;
        }
        selected.add(Number(input.value));
      }
    }
    updateSelection();
  };

  function showConfirmation(ids) {
    pending = ids;
    $("#question").textContent =
      ids.length === 1
        ? "Supprimer cette photo ?"
        : "Supprimer ces " + ids.length + " photos ?";
    $("#review").replaceChildren(
      ...ids.map((id) => {
        const img = new Image();
        img.src = "/admin/photos/" + id + "/thumb";
        img.alt = "Photo " + id;
        img.loading = "lazy";
        return img;
      }),
    );
    confirm.showModal();
  }

  $("#remove").onclick = () => showConfirmation([...selected]);
  $("#cancel").onclick = () => confirm.close();
  confirm.onclose = () => $("#review").replaceChildren();
  confirm.oncancel = (event) => {
    if ($("#commit").disabled) event.preventDefault();
  };
  $("#commit").onclick = async () => {
    $("#commit").disabled = $("#cancel").disabled = true;
    try {
      const { deleted } = await api("delete", { ids: pending });
      const notice =
        deleted === 1 ? "Photo supprimée." : deleted + " photos supprimées.";
      await load(false, notice);
    } catch (error) {
      message.textContent =
        error.message === "409"
          ? "La sélection a changé. Actualisez l’album avant de réessayer."
          : "Suppression non confirmée. Actualisez l’album.";
    } finally {
      confirm.close();
      $("#commit").disabled = $("#cancel").disabled = false;
    }
  };

  $("#preview button").onclick = () => $("#preview").close();
  $("#preview").onclose = () => $("#preview img").removeAttribute("src");

  function card(photo) {
    const node = $("#card").content.firstElementChild.cloneNode(true);
    const description = "photo " + photo.id + " de " + photo.nickname;
    const url = "/admin/photos/" + photo.id;
    const input = node.querySelector("input");
    input.setAttribute("aria-label", "Sélectionner la " + description);
    input.value = photo.id;
    input.onchange = () => {
      if (input.checked) selected.add(photo.id);
      else selected.delete(photo.id);
      updateSelection();
    };
    node.querySelector("img").src = url + "/thumb";
    const enlarge = node.querySelector(".enlarge");
    enlarge.setAttribute("aria-label", "Agrandir la " + description);
    enlarge.onclick = () => {
      $("#preview img").src = url + "/full";
      $("#preview img").alt = description;
      $("#preview").showModal();
    };
    const trash = node.querySelector(".trash");
    trash.setAttribute("aria-label", "Supprimer la " + description);
    trash.onclick = () => showConfirmation([photo.id]);
    node.querySelector("strong").textContent = photo.nickname;
    const date = new Date(photo.created_at * 1000).toLocaleString("fr-FR", {
      dateStyle: "short",
      timeStyle: "short",
    });
    node.querySelector("p").textContent = [date, photo.challenge_label]
      .filter(Boolean)
      .join(" · ");
    return node;
  }

  async function load(append = false, notice = "") {
    library.inert = $(".actions").inert = true;
    $("#more").disabled = true;
    try {
      let page = await api(append ? "photos?before=" + cursor : "photos");
      if (append && revision !== page.revision) {
        append = false;
        page = await api("photos");
      }
      revision = page.revision;
      if (!append) {
        library.replaceChildren();
        selected.clear();
      }
      library.append(...page.items.map(card));
      cursor = page.items.at(-1)?.id;
      $("#total").textContent =
        page.total + (page.total > 1 ? " photos" : " photo");
      $("#more").hidden = !page.more;
      $("#selectAll").hidden = $("#download").hidden = !page.total;
      message.textContent = notice || (page.total ? "" : "L’album est vide.");
    } catch {
      if (!append) {
        library.replaceChildren();
        selected.clear();
        $("#total").textContent = "";
        $("#selectAll").hidden =
          $("#download").hidden =
          $("#more").hidden =
            true;
      }
      message.textContent = notice
        ? notice + " Actualisez l’album pour mettre à jour la liste."
        : "Impossible de charger l’album. Réessayez.";
    } finally {
      library.inert = $(".actions").inert = false;
      $("#more").disabled = false;
      updateSelection();
    }
  }
  $("#more").onclick = () => load(true);
  $("#refresh").onclick = () => load();
  load();
}

window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});

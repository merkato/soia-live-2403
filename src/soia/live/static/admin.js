"use strict";
const $ = (id) => document.getElementById(id);
const make = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
let areas = [], me = "";

async function api(url, method = "GET", body) {
  let response;
  try {
    response = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  } catch { throw new Error("Brak połączenia z serwerem."); }
  if (response.status === 401) {
    location.assign("/logowanie?dalej=/administracja");
    throw new Error("Zaloguj się ponownie.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Sprawdź wpisane dane.");
  return data;
}

function say(text) {
  $("message").textContent = text;
  if (text) $("message").scrollIntoView({ block: "center" });
}

// Pola wyboru obszarów; przypisany obszar bez paczki na serwerze też musi być widoczny.
function areaChecks(chosen) {
  const gone = chosen.filter((code) => !areas.some((area) => area.code === code)).map((code) => ({ code, name: "obszar bez danych na serwerze" }));
  return [...areas, ...gone].map((area) => {
    const input = make("input", { type: "checkbox", value: area.code, checked: chosen.includes(area.code), defaultChecked: chosen.includes(area.code) });
    return make("label", { className: "check" }, input, ` ${area.name} (${area.code.replaceAll("-", ", ")})`);
  });
}
const checkedAreas = (node) => [...node.querySelectorAll("input:checked")].map((input) => input.value);

function showLink(login, code) {
  $("link-title").textContent = `Link do ustawienia hasła dla: ${login}`;
  $("link").value = `${location.origin}/logowanie#kod=${code}`;
  $("new-link").hidden = false;
  $("new-link").focus();
  $("new-link").scrollIntoView({ block: "center" });
}

function userForm(user) {
  const own = user.login === me;
  const state = !user.active ? "konto zablokowane" : user.password_set ? "hasło ustawione"
    : user.link_active ? "czeka na ustawienie hasła" : "bez hasła, link wygasł";
  const name = make("input", { value: user.name, defaultValue: user.name, maxLength: 80, required: true });
  const checks = make("div", {}, ...areaChecks(user.areas));
  const admin = make("input", { type: "checkbox", checked: user.admin, defaultChecked: user.admin, disabled: own });
  const save = make("button", { className: "primary", textContent: "Zapisz zmiany", disabled: true });
  const reset = make("button", { type: "button", textContent: "Nowy link do hasła", hidden: own || !user.active });
  const block = make("button", { type: "button", textContent: user.active ? "Zablokuj konto" : "Odblokuj konto", hidden: own });
  const url = `/api/admin/users/${encodeURIComponent(user.login)}`;
  const form = make("form", { className: user.active ? "" : "blocked", autocomplete: "off" },
    make("h3", { textContent: user.login }),
    make("p", { className: "muted", textContent: `${own ? "Twoje konto, " : ""}${state}` }),
    make("label", { className: "field" }, "Imię i nazwisko lub jednostka ", name),
    make("fieldset", {}, make("legend", { textContent: "Obszary" }), checks),
    make("label", { className: "check" }, admin, " Administrator: zarządza kontami i otwiera wszystkie obszary"),
    make("div", { className: "buttons" }, save, reset, block));
  form.oninput = () => { save.disabled = false; };
  form.onsubmit = (event) => {
    event.preventDefault();
    act(form, () => api(url, "PUT", { name: name.value, areas: checkedAreas(checks), ...(own ? {} : { admin: admin.checked }) }));
  };
  reset.onclick = () => {
    if (!confirm(`Utworzyć nowy link dla ${user.login}? Obecne hasło przestanie działać, a otwarte sesje się zakończą.`)) return;
    act(form, async () => showLink(user.login, (await api(`${url}/reset`, "POST")).code));
  };
  block.onclick = () => {
    if (user.active && !confirm(`Zablokować konto ${user.login}? Ta osoba od razu straci dostęp.`)) return;
    act(form, () => api(url, "PUT", { active: !user.active }));
  };
  return form;
}

// Po zmianie odświeża tylko to konto, więc niezapisane zmiany w innych zostają.
async function act(form, change) {
  say("");
  const buttons = [...form.querySelectorAll("button")].map((button) => [button, button.disabled]);
  for (const [button] of buttons) button.disabled = true;
  try {
    await change();
    const { users } = await api("/api/admin/users");
    const login = form.querySelector("h3").textContent;
    form.replaceWith(userForm(users.find((user) => user.login === login)));
  } catch (error) {
    for (const [button, disabled] of buttons) button.disabled = disabled;
    say(error.message);
  }
}

$("new").onsubmit = async (event) => {
  event.preventDefault();
  say("");
  const button = event.submitter ?? $("new").querySelector("button"), login = $("new-login").value.trim().toLowerCase();
  button.disabled = true;
  try {
    const { code } = await api("/api/admin/users", "POST", { login, name: $("new-name").value, areas: checkedAreas($("new-areas")), admin: $("new-admin").checked });
    $("new").reset();
    showLink(login, code);
    const { users } = await api("/api/admin/users");
    const at = users.findIndex((user) => user.login === login);
    $("users").insertBefore(userForm(users[at]), $("users").children[at] ?? null);
    $("count").textContent = `(${users.length})`;
  } catch (error) { say(error.message); }
  button.disabled = false;
};
$("copy").onclick = async () => {
  try { await navigator.clipboard.writeText($("link").value); $("copy").textContent = "Skopiowano"; setTimeout(() => { $("copy").textContent = "Kopiuj link"; }, 2000); }
  catch { $("link").select(); say("Nie udało się skopiować. Zaznaczony link skopiuj klawiszami Ctrl+C."); }
};
$("hide-link").onclick = () => { $("link").value = ""; $("new-link").hidden = true; };

(async () => {
  me = (await api("/api/session")).user.login;
  const data = await api("/api/admin/users");
  areas = data.areas;
  $("new-areas").replaceChildren(...areaChecks([]));
  $("users").replaceChildren(...data.users.map(userForm));
  $("count").textContent = `(${data.users.length})`;
})().catch((error) => { $("users").replaceChildren(); $("new").hidden = true; say(error.message); });

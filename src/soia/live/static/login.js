"use strict";
const $ = (id) => document.getElementById(id);
// Kod jest po znaku #, więc nie trafia do dzienników serwera ani do nagłówków.
const code = location.hash.match(/^#kod=([\w-]+)$/)?.[1];
const next = new URLSearchParams(location.search).get("dalej") ?? "";
// Tylko adresy tej aplikacji: link nie może przekierować na obcą stronę.
const target = /^\/([\d-]+\/(#s=[\w-]+)?|administracja)$/.test(next) ? next : "/";

if (code) {
  history.replaceState(null, "", "/logowanie");
  $("heading").textContent = "Ustaw hasło";
  $("login-field").hidden = true;
  $("login").required = false;
  $("repeat-field").hidden = false;
  $("repeat").required = true;
  $("password").autocomplete = "new-password";
  $("password").minLength = 12;
  $("submit").textContent = "Zapisz i zaloguj";
  $("help").textContent = "Co najmniej 12 znaków. Link działa tylko raz.";
}

$("form").onsubmit = async (event) => {
  event.preventDefault();
  $("error").textContent = "";
  const password = $("password").value;
  if (code && password !== $("repeat").value) {
    $("error").textContent = "Hasła nie są takie same.";
    return;
  }
  $("submit").disabled = true;
  try {
    const response = await fetch(code ? "/api/password" : "/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(code ? { code, password } : { login: $("login").value, password }),
    });
    if (response.ok) {
      location.assign(target);
      return;
    }
    const { detail } = await response.json();
    $("error").textContent = typeof detail === "string" ? detail : "Sprawdź wpisane dane.";
  } catch {
    $("error").textContent = "Brak połączenia z serwerem.";
  }
  $("submit").disabled = false;
};
$(code ? "password" : "login").focus();

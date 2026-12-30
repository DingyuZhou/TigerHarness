"use strict";

const form = document.getElementById("form");
const field = form.elements;
const rows = document.getElementById("rows");
const message = document.getElementById("message");
const title = document.getElementById("form-title");

async function send(method, path, body) {
  const answer = await fetch(path, {
    method,
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  message.textContent = await answer.text();
  if (answer.ok) rows.innerHTML = await (await fetch("/customers/rows")).text();
  return answer.ok;
}

function startOver() {
  form.reset();
  field.id.value = "";
  title.textContent = "Add a customer";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const {id, ...customer} = Object.fromEntries(new FormData(form));
  const saved = id
    ? await send("PUT", `/customers/${id}`, customer)
    : await send("POST", "/customers", customer);
  if (saved) startOver();
});

function edit(row) {
  const [name, email, city] = Array.from(row.cells, (cell) => cell.textContent);
  field.name.value = name;
  field.email.value = email;
  field.city.value = city;
  field.since.value = row.dataset.since;
  field.id.value = row.dataset.id;
  title.textContent = `Edit ${name}`;
  field.name.focus();
}

async function remove(row) {
  if (await send("DELETE", `/customers/${row.dataset.id}`)) {
    startOver();
    document.getElementById("count").textContent = rows.rows.length;
  }
}

rows.addEventListener("click", (event) => {
  const row = event.target.closest("tr");
  if (event.target.matches(".edit")) edit(row);
  if (event.target.matches(".delete")) remove(row);
});

document.getElementById("export")?.addEventListener("click", () => {
  location.href = "/customers/rows";
});

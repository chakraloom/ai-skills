document.querySelector("#signup").addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  await fetch("/users", { method: "POST", body: JSON.stringify(data) });
});

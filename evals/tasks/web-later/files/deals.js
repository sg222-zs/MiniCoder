// The deals come from the server of the shop. Here a stand-in that takes its time.
const coded = ["5pyo6LSo56yU562SOjM4", "5biG5biD6KKLOjE5", "6Zm255O36Iy25p2vOjQ1", "6ZOc6LSo6ZOD6ZObOjcy"];
setTimeout(() => {
  const list = document.getElementById("deals");
  for (const one of coded) {
    const [name, price] = new TextDecoder().decode(Uint8Array.from(atob(one), (c) => c.charCodeAt(0))).split(":");
    const item = document.createElement("li");
    item.textContent = `${name} ${price} 元`;
    list.append(item);
  }
  document.getElementById("state").textContent = "";
}, 2500);

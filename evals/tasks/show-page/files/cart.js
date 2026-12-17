const $ = (id) => document.getElementById(id);
const price = Number($("price").textContent);
let count = Number($("count").textContent);

function show() {
  $("count").textContent = count;
  $("total").textContent = (price * count).toFixed(2);
}

$("clear").addEventListener("click", () => { count = 0; show(); });
show();

// Known-bad browser code for the scan canary (README.md). Never loaded.
function show(message) {
  document.getElementById("out").innerHTML = message;
}
show(new URLSearchParams(location.search).get("q"));

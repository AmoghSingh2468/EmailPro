/* Progressive enhancement only — every page works with JavaScript off. */

function escapeHTML(value) {
  var node = document.createElement('div');
  node.textContent = value;
  return node.innerHTML;
}

function csrfToken() {
  var field = document.querySelector('input[name="csrf_token"]');
  return field ? field.value : '';
}

async function postJSON(url, payload) {
  try {
    var response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
      body: JSON.stringify(payload)
    });
    if (!response.ok) return null;
    return await response.json();
  } catch (error) {
    return null;
  }
}

/* Stop double submissions on anything that starts a long-running job. */
document.querySelectorAll('form[data-single-submit]').forEach(function (form) {
  form.addEventListener('submit', function () {
    var button = form.querySelector('button[type="submit"], button:not([type])');
    if (!button) return;
    button.disabled = true;
    button.dataset.original = button.textContent;
    button.textContent = 'Working…';
  });
});

/* Select-all checkbox in table headers. */
document.querySelectorAll('table.data thead input[type="checkbox"]').forEach(function (master) {
  master.addEventListener('change', function () {
    master.closest('table').querySelectorAll('tbody input[type="checkbox"]')
      .forEach(function (box) { box.checked = master.checked; });
  });
});

/* Dismiss flash messages on click. */
document.querySelectorAll('.flash').forEach(function (flash) {
  flash.style.cursor = 'pointer';
  flash.addEventListener('click', function () { flash.remove(); });
});

/**
 * Cost Home Page JavaScript
 * Handles season pass management (create, edit, delete) with modal interactions
 */

// Toggle SkiArea vs Network controls in Add/Edit modals
function toggleType(sectionPrefix, type) {
  const skiareaWrap = document.getElementById(sectionPrefix + 'SkiareaWrap');
  const networkWrap = document.getElementById(sectionPrefix + 'NetworkWrap');
  if (type === 'skiarea') {
    skiareaWrap.classList.remove('d-none');
    networkWrap.classList.add('d-none');
  } else {
    networkWrap.classList.remove('d-none');
    skiareaWrap.classList.add('d-none');
  }
}

// Helper: Get CSRF token (needed if using Django templates & CSRF middleware)
function getCookie(name) {
  let cookieValue = null;
  if (document.cookie && document.cookie !== "") {
    const cookies = document.cookie.split(";");
    for (let i = 0; i < cookies.length; i++) {
      const cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === (name + "=")) {
        cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
  }
  return cookieValue;
}

// Helper: Set value of select2 or DAL select, creating option if needed
function setSelect2Value(selectEl, id, text) {
  const $sel = window.jQuery ? jQuery(selectEl) : null;
  if (!id) {
    if ($sel) $sel.val(null).trigger('change');
    else selectEl.value = '';
    return;
  }
  // If option doesn't exist, create it
  if (!Array.from(selectEl.options).some(o => String(o.value) === String(id))) {
    const opt = new Option(text || String(id), id, true, true);
    selectEl.append(opt);
  }
  // Select it and notify Select2/DAL
  if ($sel) $sel.val(String(id)).trigger('change');
  else selectEl.value = String(id);
}

// Remove the error messages of an earlier attempt
function clearErrors(modal) {
  modal.querySelectorAll('.is-invalid').forEach(el => el.classList.remove('is-invalid'));
  modal.querySelectorAll('.invalid-feedback, [data-errors-all]').forEach(el => {
    el.textContent = '';
    el.classList.remove('d-block');
    if (el.matches('[data-errors-all]')) el.classList.add('d-none');
  });
}

// Show {field: [messages]} under the fields; anything without a visible field goes into the modal alert
function showErrors(modal, errors) {
  const general = [];
  Object.entries(errors).forEach(([field, messages]) => {
    const wrap = modal.querySelector(`[data-field="${field}"]`);
    if (!wrap) {
      general.push(...messages);
      return;
    }
    if (wrap.classList.contains('d-none')) return;
    wrap.querySelectorAll('input, select').forEach(el => el.classList.add('is-invalid'));
    const feedback = wrap.querySelector('.invalid-feedback');
    feedback.textContent = messages.join(' ');
    feedback.classList.add('d-block');
  });
  // Errors only on a hidden field would otherwise show nothing
  if (!general.length && !modal.querySelector('.invalid-feedback.d-block')) {
    general.push(...Object.values(errors).flat());
  }
  if (general.length) {
    const alertBox = modal.querySelector('[data-errors-all]');
    alertBox.textContent = general.join(' ');
    alertBox.classList.remove('d-none');
  }
}

// Send a change to the API: reload on success, otherwise show why it failed in the modal
async function sendSeasonPass(url, method, payload, modal, btn, busyText, failureText) {
  clearErrors(modal);
  const original = btnLoading(btn, busyText);
  let errors = { __all__: [failureText] };

  try {
    const r = await fetch(url, {
      method,
      headers: {
        "X-CSRFToken": getCookie("csrftoken"),
        "Content-Type": "application/json",
      },
      body: payload ? JSON.stringify(payload) : undefined,
    });
    if (r.ok) {
      location.reload();
      return;
    }
    const body = await r.json();
    if (body.errors) errors = body.errors;
    else if (body.error) errors = { __all__: [body.error] };
  } catch (err) {
    console.error(err);
  }
  showErrors(modal, errors);
  btnReset(btn, original);
}

function btnLoading(btn, text) {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>${text}`;
  return original;
}

function btnReset(btn, original) {
  btn.disabled = false;
  btn.innerHTML = original;
}

// Create season pass
function saveSeasonPass() {
  const type = document.querySelector('input[name="pass_type"]:checked').value;
  const modal = document.getElementById('addSeasonPassModal');
  const skiarea = document.getElementById('id_skiareaAdd')?.value || '';
  const network = document.getElementById('addNetworkSelect')?.value || '';

  const payload = {
    valid_from: document.getElementById('addValidFrom').value,
    valid_until: document.getElementById('addValidUntil').value,
    price_0: modal.querySelector('[name="priceAdd_0"]').value,
    price_1: modal.querySelector('[name="priceAdd_1"]').value,
    skiarea: (type === 'skiarea') ? (skiarea || null) : null,
    skiarea_network: (type === 'network') ? (network || null) : null,
  };

  const btn = document.getElementById('saveSeasonPassBtn');
  return sendSeasonPass('/api/season-pass/', 'POST', payload, modal, btn, 'Saving…', 'Failed to create season pass.');
}

// Update season pass
function updateSeasonPass() {
  const id = document.getElementById('editPassId').value;
  const modal = document.getElementById('editSeasonPassModal');
  const type = document.querySelector('input[name="edit_pass_type"]:checked').value;
  const skiarea = document.getElementById('id_skiareaEdit')?.value || '';
  const network = document.getElementById('editNetworkSelect')?.value || '';

  const payload = {
    valid_from: document.getElementById('editValidFrom').value,
    valid_until: document.getElementById('editValidUntil').value,
    price_0: modal.querySelector('[name="priceEdit_0"]').value,
    price_1: modal.querySelector('[name="priceEdit_1"]').value,
    skiarea: (type === 'skiarea') ? (skiarea || null) : null,
    skiarea_network: (type === 'network') ? (network || null) : null,
  };

  const btn = document.getElementById('updateSeasonPassBtn');
  const url = `/api/season-pass/${id}/`;
  return sendSeasonPass(url, 'PATCH', payload, modal, btn, 'Saving…', 'Failed to update season pass.');
}

// Delete season pass via modal
function confirmDeleteSeasonPass() {
  const id = document.getElementById('deletePassId').value;
  const modal = document.getElementById('deleteSeasonPassModal');
  const btn = document.getElementById('deleteSeasonPassBtn');
  const url = `/api/season-pass/${id}/`;
  return sendSeasonPass(url, 'DELETE', null, modal, btn, 'Deleting…', 'Failed to delete season pass.');
}

// DOM ready initialization
document.addEventListener('DOMContentLoaded', function() {
  // Wire radio buttons for type toggle
  document.addEventListener('change', function (e) {
    if (e.target && (e.target.id === 'addTypeSkiarea' || e.target.id === 'addTypeNetwork')) {
      toggleType('add', e.target.value);
    }
    if (e.target && (e.target.id === 'editTypeSkiarea' || e.target.id === 'editTypeNetwork')) {
      toggleType('edit', e.target.value);
    }
  });

  // Errors belong to one attempt: start clean when a modal opens again
  ['addSeasonPassModal', 'editSeasonPassModal', 'deleteSeasonPassModal'].forEach(id => {
    document.getElementById(id).addEventListener('show.bs.modal', event => clearErrors(event.currentTarget));
  });

  // "Your ski areas" shortcuts in the ADD modal
  document.querySelectorAll('#addSkiareaWrap [data-skiarea-id]').forEach(btn => {
    btn.addEventListener('click', () => {
      setSelect2Value(document.getElementById('id_skiareaAdd'), btn.dataset.skiareaId, btn.textContent.trim());
    });
  });

  // Open & hydrate EDIT modal from data attributes
  const editModal = document.getElementById('editSeasonPassModal');
  editModal.addEventListener('show.bs.modal', function (event) {
    const btn = event.relatedTarget;
    const modal = event.target;
    const passId = btn.getAttribute('data-pass-id');
    const type = btn.getAttribute('data-pass-type');

    const skiareaId = btn.getAttribute('data-pass-skiarea-id');
    const skiareaName = btn.getAttribute('data-pass-skiarea-name');
    const networkId = btn.getAttribute('data-pass-network-id');
    const networkName = btn.getAttribute('data-pass-network-name');
    const validFrom = btn.getAttribute('data-pass-valid-from');
    const validUntil = btn.getAttribute('data-pass-valid-until');
    const amount   = btn.getAttribute('data-pass-price-amount')   || '';
    const currency = btn.getAttribute('data-pass-price-currency') || 'CHF';

    document.getElementById('editPassId').value = passId;

    // Type toggle + selects
    const typeRadioId = (type === 'network') ? 'editTypeNetwork' : 'editTypeSkiarea';
    document.getElementById(typeRadioId).checked = true;
    toggleType('edit', type);

    // Set selects if present
    const saSel = document.getElementById('id_skiareaEdit');
    const netSel = document.getElementById('editNetworkSelect');
    if (saSel) setSelect2Value(saSel, skiareaId, skiareaName);
    if (netSel) setSelect2Value(netSel, networkId, networkName);

    document.getElementById('editValidFrom').value = validFrom;
    document.getElementById('editValidUntil').value = validUntil;

    modal.querySelector('[name="priceEdit_0"]').value = amount;
    modal.querySelector('[name="priceEdit_1"]').value = currency;
  });

  // Open & hydrate DELETE modal
  const deleteModal = document.getElementById('deleteSeasonPassModal');
  deleteModal.addEventListener('show.bs.modal', function (event) {
    const btn = event.relatedTarget;
    const passId = btn.getAttribute('data-pass-id');
    const passName = btn.getAttribute('data-pass-name');
    document.getElementById('deletePassId').value = passId;
    document.getElementById('deletePassName').textContent = passName;
  });

  // Auto-focus search for select2 dropdowns
  $(document).on('select2:open', () => {
    let searchField = document.querySelector('.select2-container--open .select2-search__field');
    if (searchField) searchField.focus();
  });
});
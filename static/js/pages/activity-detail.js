/*
 * Activity detail page.
 * Data comes from the JSON element #activity-detail-data (Django json_script).
 * Globals exposed for inline onclick handlers in the template:
 *   editActivityTitle, editLiftRide, saveLiftRide, updateLiftRide, deleteLiftRide,
 *   deletePisteRide, deleteActivity, updateStravaDescription
 */
(function () {
  'use strict';

  var dataEl = document.getElementById('activity-detail-data');
  if (!dataEl) return; // stale cache or wrong page: exit quietly

  var pageData;
  try {
    pageData = JSON.parse(dataEl.textContent);
  } catch (_) {
    return;
  }
  var urls = pageData.urls || {};

  // Detail URLs are reversed with id 0; swap in the real id.
  function withId(template, id) {
    return template.replace(/\/0\/$/, '/' + encodeURIComponent(id) + '/');
  }

  // ---- Elevation profile chart ----
  function initElevationChart() {
    var lapData = pageData.lapChartData;
    var ctx = document.getElementById('elevationChart');
    if (!ctx || !lapData || !lapData.length || typeof Chart === 'undefined' || !window.SlopelogCharts) return;

    var hasDescent = lapData.some(function (d) { return d.descent; });
    if (!hasDescent) return;

    var labels = lapData.map(function (d) { return 'Lap ' + d.lap; });
    var descents = lapData.map(function (d) { return d.descent || 0; });
    var maxSpeeds = lapData.map(function (d) { return d.max_speed_kmh; });
    var hasSpeed = maxSpeeds.some(function (s) { return s !== null; });

    var datasets = [
      {
        label: 'Descent (m)',
        data: descents,
        borderWidth: 1.5,
        borderRadius: 5,
        type: 'bar',
        yAxisID: 'y',
      },
    ];

    if (hasSpeed) {
      datasets.push({
        label: 'Max speed (km/h)',
        data: maxSpeeds,
        backgroundColor: 'transparent',
        borderWidth: 2,
        type: 'line',
        yAxisID: 'y2',
        tension: 0.3,
        pointRadius: 3,
      });
    }

    var scales = {
      x: { grid: { display: false }, ticks: { font: { size: 11 } } },
      y: {
        ticks: { font: { size: 11 } },
        title: { display: true, text: 'Descent (m)', font: { size: 11 } },
      },
    };
    if (hasSpeed) {
      scales.y2 = {
        position: 'right',
        grid: { display: false },
        ticks: { font: { size: 11 } },
        title: { display: true, text: 'Speed (km/h)', font: { size: 11 } },
      };
    }

    var chart = new Chart(ctx, {
      data: { labels: labels, datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            display: hasSpeed,
            labels: { font: { size: 11 } },
          },
          tooltip: {
            callbacks: {
              label: function (c) {
                return c.dataset.yAxisID === 'y2'
                  ? ' Max speed: ' + c.raw + ' km/h'
                  : ' Descent: ' + c.raw + ' m';
              },
            },
          },
        },
        scales: scales,
      },
    });

    SlopelogCharts.register(chart, function (c, theme) {
      var bars = c.data.datasets[0];
      bars.backgroundColor = theme.colors[0];
      bars.borderColor = theme.primaryOutline;
      var line = c.data.datasets[1];
      if (line) {
        line.borderColor = theme.colors[3];
        line.pointBackgroundColor = theme.colors[3];
      }
      var s = c.options.scales;
      [s.x, s.y, s.y2].forEach(function (axis) {
        if (!axis) return;
        axis.ticks.color = theme.muted;
        if (axis.title) axis.title.color = theme.muted;
      });
      s.y.grid.color = theme.grid;
      c.options.plugins.legend.labels.color = theme.text;
    });
  }

  // ---- Map ----
  function initMap() {
    if (typeof L === 'undefined' || !document.getElementById('mainMap') || !pageData.geojson) return;
    var map = L.map('mainMap', {
      zoomControl: true,
      scrollWheelZoom: false,
      doubleClickZoom: true,
      touchZoom: true,
      boxZoom: true,
      keyboard: true,
      zoomAnimation: !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    }).setView([pageData.centroid.lat, pageData.centroid.lng], 13);

    SlopelogMap.addBaseLayer(map);

    var trackLayer = L.geoJSON(pageData.geojson, {
      style: {
        // Tiles stay light in both themes, so this token is the same dark blue in both.
        color: getComputedStyle(document.documentElement).getPropertyValue('--sl-btn-primary-bg').trim(),
        weight: 4,
        opacity: 0.8,
        lineCap: 'round',
        lineJoin: 'round',
      },
    }).addTo(map);

    map.fitBounds(trackLayer.getBounds(), { padding: [20, 20] });
  }

  // ---- Completeness card ----
  function initCompleteness() {
    var card = document.getElementById('completeness-' + pageData.activityId);
    if (!card) return;

    fetch(urls.completenessApi, {
      method: 'GET',
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        var percentage = Math.round(Number(data.daily_completion_percentage) || 0);
        var liftsUsed = Number(data.lifts_used_today) || 0;
        var totalLifts = Number(data.total_lifts_available) || 0;
        var newLifts = Number(data.new_lifts_discovered) || 0;

        var badgeClass = 'body-secondary';
        if (percentage >= 75) badgeClass = 'success';
        else if (percentage >= 50) badgeClass = 'warning';
        else if (percentage >= 25) badgeClass = 'primary';

        var badgeIcon = 'pie-chart';
        if (percentage >= 75) badgeIcon = 'trophy';
        else if (percentage >= 50) badgeIcon = 'award';

        // Only numbers and fixed class names are interpolated here.
        card.innerHTML =
          '<a class="ad-area-summary">' +
          '<i class="bi bi-' + badgeIcon + ' fs-4 text-' + badgeClass + '" aria-hidden="true"></i>' +
          '<span class="ad-area-percentage">' + percentage + '%</span>' +
          '<span class="ad-strong">Area Completeness</span>' +
          '<span class="ad-muted">' + liftsUsed + ' / ' + totalLifts + ' lifts used</span>' +
          (newLifts > 0 ? '<span class="badge bg-success">+' + newLifts + ' new!</span>' : '') +
          '</a>';
        if (urls.skiAreaCompleteness) {
          card.querySelector('a').setAttribute('href', urls.skiAreaCompleteness);
        }
      })
      .catch(function (error) {
        console.error('Error loading completeness:', error);
        card.innerHTML =
          '<div class="ad-area-summary">' +
          '<i class="bi bi-exclamation-triangle" aria-hidden="true"></i>' +
          '<span class="ad-muted">Completeness unavailable</span>' +
          '</div>';
      });
  }

  // ---- Prefill timestamp when a lap is selected in the Add Lift Ride modal ----
  function initLapSelect() {
    var lapSelect = document.getElementById('lapSelect');
    if (!lapSelect) return;
    var lapStartTimes = pageData.lapStartTimes || {};
    lapSelect.addEventListener('change', function () {
      var time = lapStartTimes[this.value];
      var input = document.getElementById('timestampInput');
      if (time && input) input.value = time;
    });
  }

  // ---- fetch helpers ----
  async function parseJSONSafe(response) {
    if (response.status === 204) return null;
    var ct = response.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      try { return await response.json(); } catch (_) { return null; }
    }
    var text = await response.text();
    return text ? { detail: text } : null;
  }

  function getCookie(name) {
    var cookieValue = null;
    if (document.cookie && document.cookie !== '') {
      var cookies = document.cookie.split(';');
      for (var i = 0; i < cookies.length; i++) {
        var cookie = cookies[i].trim();
        if (cookie.substring(0, name.length + 1) === (name + '=')) {
          cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
          break;
        }
      }
    }
    return cookieValue;
  }

  function jsonHeaders() {
    return {
      'Content-Type': 'application/json',
      'X-CSRFToken': getCookie('csrftoken'),
    };
  }

  function csrfHeaders() {
    return { 'X-CSRFToken': getCookie('csrftoken') };
  }

  function btnLoading(btn, text) {
    var original = btn.innerHTML;
    btn.disabled = true;
    // Fixed markup; `text` is always a literal from this file.
    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>' + text;
    return original;
  }

  function btnReset(btn, original) {
    btn.disabled = false;
    btn.innerHTML = original;
  }

  // ---- toasts (message goes through textContent) ----
  function showToast(id, message, fallback) {
    var toast = document.getElementById(id);
    if (!toast) return;
    toast.querySelector('.toast-body').textContent = message || fallback;
    new bootstrap.Toast(toast).show();
  }
  function showSuccessToast(message) { showToast('successToast', message, '✅ Success!'); }
  function showErrorToast(message) { showToast('errorToast', message, '❌ Something went wrong.'); }
  function showInfoToast(message) { showToast('infoToast', message, 'ℹ️ Info message.'); }
  // Kept for parity with the previous page script.
  window.showSuccessToast = showSuccessToast;
  window.showErrorToast = showErrorToast;
  window.showInfoToast = showInfoToast;

  // ---- lift rides ----
  window.editLiftRide = function (liftRideId, btn) {
    document.getElementById('editLiftRideId').value = liftRideId;
    document.getElementById('editLapSelect').value = btn.dataset.lapId;
    document.getElementById('editLiftSelect').value = btn.dataset.aerialwayId;
    document.getElementById('editDirectionSelect').value = btn.dataset.uphill;
    document.getElementById('editTimestampInput').value = btn.dataset.timestamp;
    var modal = document.getElementById('editLiftRideModal');
    // Return focus to the row's button when the dialog closes.
    modal.addEventListener('hidden.bs.modal', function () { btn.focus(); }, { once: true });
    bootstrap.Modal.getOrCreateInstance(modal).show();
  };

  window.saveLiftRide = async function () {
    var form = document.getElementById('addLiftRideForm');
    var data = Object.fromEntries(new FormData(form));
    var btn = document.getElementById('saveLiftRideBtn');
    var original = btnLoading(btn, 'Saving…');

    try {
      var res = await fetch(urls.liftRideCreate, {
        method: 'POST',
        headers: jsonHeaders(),
        body: JSON.stringify(data),
      });
      var payload = await parseJSONSafe(res);

      if (res.status === 201) {
        showSuccessToast('Lift ride added successfully!');
        bootstrap.Modal.getInstance(document.getElementById('addLiftRideModal')).hide();
        location.reload();
        return;
      }

      var msg = (payload && (payload.error || payload.detail)) || 'Failed to create lift ride.';
      console.error('Create failed:', msg);
      showErrorToast(msg);
    } catch (err) {
      console.error('Network error:', err);
      showErrorToast('Network error while creating lift ride.');
    } finally {
      btnReset(btn, original);
    }
  };

  window.updateLiftRide = async function () {
    var form = document.getElementById('editLiftRideForm');
    var data = Object.fromEntries(new FormData(form));
    var liftRideId = document.getElementById('editLiftRideId').value;
    var btn = document.getElementById('updateLiftRideBtn');
    var original = btnLoading(btn, 'Saving…');

    try {
      var res = await fetch(withId(urls.liftRideDetail, liftRideId), {
        method: 'PATCH',
        headers: jsonHeaders(),
        body: JSON.stringify(data),
      });
      var payload = await parseJSONSafe(res);

      if (res.ok) {
        showSuccessToast('Lift ride updated successfully!');
        bootstrap.Modal.getInstance(document.getElementById('editLiftRideModal')).hide();
        location.reload();
        return;
      }

      var msg = (payload && (payload.error || payload.detail)) || 'Failed to update lift ride.';
      console.error('Update failed:', msg);
      showErrorToast(msg);
    } catch (err) {
      console.error('Network error:', err);
      showErrorToast('Network error while updating lift ride.');
    } finally {
      btnReset(btn, original);
    }
  };

  // Remove a ride row without dropping focus to <body>: next row, else previous, else the section heading.
  function removeRideRow(row, emptyId, emptyText) {
    var list = row.parentElement;
    var section = list.closest('section');
    var neighbour = row.nextElementSibling || row.previousElementSibling;
    row.remove();

    // Keep the "Show N rides under 500 m" count right, and drop the block with its last ride.
    var collapsed = list.closest('details');
    if (collapsed) {
      var left = collapsed.querySelectorAll('.ad-item').length;
      collapsed.querySelector('[data-short-count]').textContent = left;
      if (!left) collapsed.remove();
    }

    if (!section.querySelector('.ad-item')) {
      list = section.querySelector('.ad-list');
      var empty = document.createElement('li');
      empty.className = 'ad-empty';
      empty.id = emptyId;
      empty.textContent = emptyText;
      list.appendChild(empty);
    }

    var target = neighbour && neighbour.querySelector('button[onclick^="delete"]');
    (target || section.querySelector('h2')).focus();

    // Deleting a ride is a manual edit, which a reprocess would undo.
    var reprocess = document.getElementById('reprocessBtn');
    if (reprocess) reprocess.dataset.confirm = 'Your manual lift and piste edits will be replaced. Reprocess anyway?';
  }

  window.deleteLiftRide = async function (liftRideId, btn) {
    if (!confirm('Are you sure you want to delete this lift ride?')) return;
    var original = btnLoading(btn, '');

    try {
      var res = await fetch(withId(urls.liftRideDetail, liftRideId), {
        method: 'DELETE',
        headers: csrfHeaders(),
      });

      if (res.status === 204) {
        var row = document.querySelector('[data-lift-id="' + liftRideId + '"]');
        if (row) removeRideRow(row, 'noLiftRidesRow', 'No lift rides recorded');
        showSuccessToast('Lift ride deleted successfully!');
        return;
      }

      var payload = await parseJSONSafe(res);
      var msg = (payload && (payload.error || payload.detail)) || 'Failed to delete lift ride.';
      console.error('Delete failed:', msg);
      showErrorToast(msg);
    } catch (err) {
      console.error('Network error:', err);
      showErrorToast('Network error while deleting lift ride.');
    } finally {
      btnReset(btn, original);
    }
  };

  // ---- piste rides ----
  window.deletePisteRide = async function (pisteRideId, btn) {
    if (!confirm('Are you sure you want to delete this piste ride?')) return;
    var original = btnLoading(btn, '');

    try {
      var res = await fetch(withId(urls.pisteRideDetail, pisteRideId), {
        method: 'DELETE',
        headers: csrfHeaders(),
      });

      if (res.status === 204) {
        var row = document.querySelector('[data-piste-id="' + pisteRideId + '"]');
        if (row) removeRideRow(row, 'noPisteRidesRow', 'No piste rides recorded');
        showSuccessToast('Piste ride deleted successfully!');
        return;
      }

      var payload = await parseJSONSafe(res);
      var msg = (payload && (payload.error || payload.detail)) || 'Failed to delete piste ride.';
      console.error('Delete failed:', msg);
      showErrorToast(msg);
    } catch (err) {
      console.error('Network error:', err);
      showErrorToast('Network error while deleting piste ride.');
    } finally {
      btnReset(btn, original);
    }
  };

  // ---- activity ----
  window.deleteActivity = async function () {
    if (!confirm('Are you sure you want to permanently delete this activity? This action cannot be undone.')) return;

    var btn = document.getElementById('deleteActivityBtn');
    var original = btnLoading(btn, 'Deleting…');

    try {
      var res = await fetch(urls.activityApi, {
        method: 'DELETE',
        headers: csrfHeaders(),
      });

      if (res.status === 204) {
        window.location.href = urls.activityList + '?deleted=1';
        return;
      }

      var payload = await parseJSONSafe(res);
      var msg = (payload && (payload.error || payload.detail)) || 'Failed to delete activity.';
      console.error('Delete failed:', msg);
      alert('Error: ' + msg);
    } catch (err) {
      console.error('Network error:', err);
      alert('Network error while deleting activity.');
    } finally {
      btnReset(btn, original);
    }
  };

  window.updateStravaDescription = async function () {
    if (!confirm('Update the Strava description with lift ride information?')) return;

    var btn = document.getElementById('updateStravaBtn');
    var original = btnLoading(btn, 'Updating…');

    try {
      var res = await fetch(urls.updateStravaDescription, {
        method: 'POST',
        headers: csrfHeaders(),
      });
      var payload = await parseJSONSafe(res);

      if (res.ok) {
        showSuccessToast('Strava description updated successfully!');
        setTimeout(function () { location.reload(); }, 1500);
        return;
      }

      var msg = (payload && (payload.error || payload.detail)) || 'Failed to update Strava description.';
      console.error('Update failed:', msg);
      showErrorToast(msg);
    } catch (err) {
      console.error('Network error:', err);
      showErrorToast('Network error while updating Strava description.');
    } finally {
      btnReset(btn, original);
    }
  };

  // ---- edit activity title ----
  window.editActivityTitle = function () {
    var titleElement = document.getElementById('activityTitle');
    var editBtn = document.getElementById('editTitleBtn');
    var currentTitle = titleElement.textContent.trim();

    var input = document.createElement('input');
    input.type = 'text';
    input.value = currentTitle;
    input.className = 'form-control ad-title-input';
    input.setAttribute('aria-label', 'Activity name');
    input.maxLength = 100;

    var btnContainer = document.createElement('div');
    btnContainer.className = 'd-flex gap-1';

    var saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'btn btn-success ad-icon-btn';
    saveBtn.innerHTML = '<i class="bi bi-check" aria-hidden="true"></i>';
    saveBtn.title = 'Save';
    saveBtn.setAttribute('aria-label', 'Save name');

    var cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn btn-secondary ad-icon-btn';
    cancelBtn.innerHTML = '<i class="bi bi-x" aria-hidden="true"></i>';
    cancelBtn.title = 'Cancel';
    cancelBtn.setAttribute('aria-label', 'Cancel renaming');

    btnContainer.appendChild(saveBtn);
    btnContainer.appendChild(cancelBtn);

    var container = titleElement.parentElement;
    container.innerHTML = '';
    // Keep a page heading while the visible one is swapped for the input.
    var hiddenHeading = document.createElement('h1');
    hiddenHeading.className = 'visually-hidden';
    hiddenHeading.textContent = currentTitle;
    container.appendChild(hiddenHeading);
    container.appendChild(input);
    container.appendChild(btnContainer);
    input.focus();
    input.select();

    function renderTitle(text) {
      container.innerHTML = '';
      var h1 = document.createElement('h1');
      h1.className = 'activity-title mb-0';
      h1.id = 'activityTitle';
      h1.textContent = text;
      container.appendChild(h1);
      container.appendChild(editBtn);
      editBtn.focus();
    }

    function cancelEdit() { renderTitle(currentTitle); }

    async function saveEdit() {
      var newTitle = input.value.trim();

      if (!newTitle) {
        showErrorToast('Activity name cannot be empty');
        input.focus();
        return;
      }
      if (newTitle === currentTitle) {
        cancelEdit();
        return;
      }

      var originalSaveHTML = saveBtn.innerHTML;
      saveBtn.disabled = true;
      saveBtn.innerHTML = '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>';

      try {
        var res = await fetch(urls.activityApi, {
          method: 'PATCH',
          headers: jsonHeaders(),
          body: JSON.stringify({ name: newTitle }),
        });
        var payload = await parseJSONSafe(res);

        if (res.ok && payload && payload.success) {
          renderTitle(payload.name);
          document.title = payload.name + ' - Activity Details';
          showSuccessToast('Activity name updated successfully!');
        } else {
          showErrorToast((payload && payload.error) || 'Failed to update activity name');
        }
      } catch (err) {
        console.error('Network error:', err);
        showErrorToast('Network error while updating activity name.');
      } finally {
        saveBtn.disabled = false;
        saveBtn.innerHTML = originalSaveHTML;
      }
    }

    saveBtn.onclick = saveEdit;
    cancelBtn.onclick = cancelEdit;
    input.onkeydown = function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        saveEdit();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        cancelEdit();
      }
    };
  };

  // Deferred scripts run after parsing, so the DOM is ready.
  initElevationChart();
  initMap();
  initCompleteness();
  initLapSelect();
})();

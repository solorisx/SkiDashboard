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
    if (!ctx || !lapData || !lapData.length || typeof Chart === 'undefined') return;

    var hasDescent = lapData.some(function (d) { return d.descent; });
    if (!hasDescent) return;

    var isDark = document.documentElement.classList.contains('dark');
    var gridColor = isDark ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.05)';
    var tickColor = isDark ? '#94a3b8' : '#64748b';

    var labels = lapData.map(function (d) { return 'Lap ' + d.lap; });
    var descents = lapData.map(function (d) { return d.descent || 0; });
    var maxSpeeds = lapData.map(function (d) { return d.max_speed_kmh; });
    var hasSpeed = maxSpeeds.some(function (s) { return s !== null; });

    var datasets = [
      {
        label: 'Descent (m)',
        data: descents,
        backgroundColor: 'rgba(14,165,233,0.55)',
        borderColor: '#0ea5e9',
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
        borderColor: '#f59e0b',
        backgroundColor: 'transparent',
        borderWidth: 2,
        type: 'line',
        yAxisID: 'y2',
        tension: 0.3,
        pointRadius: 3,
        pointBackgroundColor: '#f59e0b',
      });
    }

    var scales = {
      x: { grid: { display: false }, ticks: { color: tickColor, font: { size: 11 } } },
      y: {
        grid: { color: gridColor },
        ticks: { color: tickColor, font: { size: 11 } },
        title: { display: true, text: 'Descent (m)', color: tickColor, font: { size: 10 } },
      },
    };
    if (hasSpeed) {
      scales.y2 = {
        position: 'right',
        grid: { display: false },
        ticks: { color: '#f59e0b', font: { size: 11 } },
        title: { display: true, text: 'Speed (km/h)', color: '#f59e0b', font: { size: 10 } },
      };
    }

    new Chart(ctx, {
      data: { labels: labels, datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            display: hasSpeed,
            labels: { color: tickColor, font: { size: 11 } },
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
    }).setView([pageData.centroid.lat, pageData.centroid.lng], 13);

    SlopelogMap.addBaseLayer(map);

    var trackLayer = L.geoJSON(pageData.geojson, {
      style: {
        color: '#0d6efd',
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

        var badgeClass = 'secondary';
        if (percentage >= 75) badgeClass = 'success';
        else if (percentage >= 50) badgeClass = 'warning';
        else if (percentage >= 25) badgeClass = 'info';

        var badgeIcon = 'pie-chart';
        if (percentage >= 75) badgeIcon = 'trophy';
        else if (percentage >= 50) badgeIcon = 'award';

        // Only numbers and fixed class names are interpolated here.
        card.innerHTML =
          '<a class="text-decoration-none d-flex flex-column align-items-center justify-content-center h-100 text-center">' +
          '<i class="bi bi-' + badgeIcon + ' display-4 text-' + badgeClass + ' mb-2"></i>' +
          '<h3 class="fw-bold text-' + badgeClass + ' mb-1">' + percentage + '%</h3>' +
          '<small class="text-muted fw-medium">Area Completeness</small>' +
          '<div class="text-muted small mt-1">' + liftsUsed + ' / ' + totalLifts + ' lifts used</div>' +
          (newLifts > 0 ? '<div class="badge bg-success text-white small mt-1">+' + newLifts + ' new!</div>' : '') +
          '</a>';
        if (urls.skiAreaCompleteness) {
          card.querySelector('a').setAttribute('href', urls.skiAreaCompleteness);
        }
      })
      .catch(function (error) {
        console.error('Error loading completeness:', error);
        card.innerHTML =
          '<div class="d-flex flex-column align-items-center justify-content-center h-100 text-center">' +
          '<i class="bi bi-exclamation-triangle display-4 text-muted mb-2"></i>' +
          '<h3 class="fw-bold text-muted mb-1">--</h3>' +
          '<small class="text-muted fw-medium">Completeness unavailable</small>' +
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
    new bootstrap.Modal(document.getElementById('editLiftRideModal')).show();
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
        if (row) row.remove();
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
        if (row) row.remove();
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
    input.className = 'form-control form-control-sm';
    input.style.fontSize = titleElement.style.fontSize || '1.5rem';
    input.style.fontWeight = '700';
    input.maxLength = 100;

    var btnContainer = document.createElement('div');
    btnContainer.className = 'd-flex gap-1';

    var saveBtn = document.createElement('button');
    saveBtn.className = 'btn btn-sm btn-success';
    saveBtn.innerHTML = '<i class="bi bi-check"></i>';
    saveBtn.title = 'Save';

    var cancelBtn = document.createElement('button');
    cancelBtn.className = 'btn btn-sm btn-secondary';
    cancelBtn.innerHTML = '<i class="bi bi-x"></i>';
    cancelBtn.title = 'Cancel';

    btnContainer.appendChild(saveBtn);
    btnContainer.appendChild(cancelBtn);

    var container = titleElement.parentElement;
    container.innerHTML = '';
    container.appendChild(input);
    container.appendChild(btnContainer);
    input.focus();
    input.select();

    function renderTitle(text) {
      container.innerHTML = '';
      var h1 = document.createElement('h1');
      h1.className = 'activity-title text-dark mb-0';
      h1.id = 'activityTitle';
      h1.textContent = text;
      container.appendChild(h1);
      container.appendChild(editBtn);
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

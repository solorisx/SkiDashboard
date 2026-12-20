/*
 * Shared Leaflet base layer. All maps get their tiles from here; never hard-code a tile URL elsewhere.
 * Config comes from the #map-tile-config JSON script (see core/map_tiles.py).
 */
(function () {
  var FALLBACK = {
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    subdomains: '',
    maxZoom: 19,
    apikey: '',
    referrerPolicy: 'strict-origin-when-cross-origin'
  };

  function readConfig() {
    var el = document.getElementById('map-tile-config');
    if (!el) return FALLBACK;
    try {
      return JSON.parse(el.textContent) || FALLBACK;
    } catch (e) {
      return FALLBACK;
    }
  }

  function addBaseLayer(map) {
    var cfg = readConfig();
    var opts = {
      attribution: cfg.attribution,
      maxZoom: cfg.maxZoom,
      referrerPolicy: cfg.referrerPolicy,
      apikey: cfg.apikey
    };
    // Leaflet defaults subdomains to 'abc'; an empty string with a {s} URL would break the hosts.
    if (cfg.subdomains) opts.subdomains = cfg.subdomains;
    var layer = L.tileLayer(cfg.url, opts).addTo(map);
    // Maps created with attributionControl:false (thumbnails) still need visible attribution.
    if (!map.attributionControl) {
      L.control.attribution({ prefix: false }).addTo(map);
    }
    return layer;
  }

  window.SlopelogMap = { addBaseLayer: addBaseLayer };
})();

import overpy
import logging
import requests

logger = logging.getLogger("core")

# Sent with every OSM request; Overpass may reject library defaults.
OSM_USER_AGENT = "Slopelog/2.0 (+https://slopelog.com)"

# Overpass gives up on a query after OVERPASS_SERVER_TIMEOUT seconds; the client waits a little longer.
OVERPASS_SERVER_TIMEOUT = 25
OVERPASS_CLIENT_TIMEOUT = OVERPASS_SERVER_TIMEOUT + 5


class TimeoutOverpass(overpy.Overpass):
    """overpy calls urlopen without a timeout, so send its queries with requests instead."""

    def query(self, query):
        headers = {"User-Agent": OSM_USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"}
        response = requests.post(self.url, data=query, headers=headers, timeout=OVERPASS_CLIENT_TIMEOUT)

        if response.status_code == 200:
            content_type = response.headers.get("Content-Type")
            if content_type == "application/json":
                return self.parse_json(response.content)
            if content_type == "application/osm3s+xml":
                return self.parse_xml(response.content)
            raise overpy.exception.OverpassUnknownContentType(content_type)
        if response.status_code == 400:
            raise overpy.exception.OverpassBadRequest(query, msgs=self._error_messages(response.content))
        if response.status_code == 429:
            raise overpy.exception.OverpassTooManyRequests()
        if response.status_code == 504:
            raise overpy.exception.OverpassGatewayTimeout()
        raise overpy.exception.OverpassUnknownHTTPStatusCode(response.status_code)

    def _error_messages(self, body):
        """The error lines of an Overpass HTML error page, extracted the way overpy does it."""
        return [
            self._regex_remove_tag.sub(b"", match.group("msg")).decode("utf-8", errors="replace")
            for match in self._regex_extract_error_msg.finditer(body)
        ]


def get_osm_data(osm_id, osm_type):
    api = TimeoutOverpass()
    settings = f"[timeout:{OVERPASS_SERVER_TIMEOUT}];"
    if osm_type == "Node":
        result = api.query(f"{settings}node({osm_id});out;")
    elif osm_type == "Way":
        result = api.query(f"{settings}way({osm_id});out;")
    elif osm_type == "Relation":
        result = api.query(f"{settings}relation({osm_id});out;")
    else:
        raise ValueError(f"Invalid OSM type: {osm_type}")
    return result


def load_osm_data(osm_id, osm_type):
    result = get_osm_data(osm_id, osm_type)
    logger.debug(len(result.nodes))
    logger.debug(len(result.ways))
    nodes = result.ways[0].get_nodes(resolve_missing=True)
    logger.debug(len(nodes))

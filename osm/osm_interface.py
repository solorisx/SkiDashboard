import overpy
import logging
import requests

logger = logging.getLogger("core")

# Sent with every OSM request; Nominatim requires it and Overpass may reject library defaults.
OSM_USER_AGENT = "Slopelog/2.0 (+https://slopelog.com)"

# Overpass gives up on a query after OVERPASS_SERVER_TIMEOUT seconds; the client waits a little longer.
OVERPASS_SERVER_TIMEOUT = 25
OVERPASS_CLIENT_TIMEOUT = OVERPASS_SERVER_TIMEOUT + 5
NOMINATIM_TIMEOUT = 10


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


def get_country_code(osm_id, osm_type):
    try:
        result = get_osm_data(osm_id, osm_type)

        node = None

        if osm_type == "Way":
            way = result.ways[0]
            nodes = way.get_nodes(resolve_missing=True)
            node = nodes[0] if nodes else None

        elif osm_type == "Relation":
            relation = result.relations[0]
            relation_nodes = [member for member in relation.members if isinstance(member, overpy.RelationNode)]
            if not relation_nodes:
                logger.debug(f"No nodes found in relation {osm_id}")
                return None
            node = relation_nodes[0].resolve(resolve_missing=True)

        else:
            raise ValueError(f"Invalid OSM type: {osm_type}")

        if not node:
            logger.debug(f"No node found for OSM ID {osm_id}")
            return None

        # Try to get country code from node tags
        if node.tags:
            logger.debug(f"Node tags for {osm_id}: {node.tags}")
            country_code = node.tags.get("addr:country")
            if country_code:
                logger.debug(f"Country code for node {osm_id}: {country_code}")
                return country_code

        # Fallback to reverse geocoding using Nominatim
        logger.debug(f"Fetching country code from Nominatim API for node {osm_id}")
        url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={node.lat}&lon={node.lon}"
        response = requests.get(url, headers={"User-Agent": OSM_USER_AGENT}, timeout=NOMINATIM_TIMEOUT)

        if response.ok:
            data = response.json()
            country_code = data.get("address", {}).get("country_code")
            if country_code:
                logger.debug(f"Country code from Nominatim API for node {osm_id}: {country_code}")
                return country_code
            else:
                logger.debug(f"No country code found in Nominatim API response for node {osm_id}")
        else:
            logger.warning(f"Nominatim API request failed with status code: {response.status_code}")

    except Exception as e:
        logger.warning(f"An error occurred while fetching country code for OSM ID {osm_id}: {type(e).__name__}")

    return None


if __name__ == "__main__":
    # Example usage
    osm_id = "3508010"
    osm_type = "Relation"
    country_code = get_country_code(osm_id, osm_type)
    if country_code:
        print(f"Country code: {country_code}")
    else:
        print("Country code not found.")

    # Example usage
    osm_id = "1252016128"
    osm_type = "Way"
    country_code = get_country_code(osm_id, osm_type)
    if country_code:
        print(f"Country code: {country_code}")
    else:
        print("Country code not found.")

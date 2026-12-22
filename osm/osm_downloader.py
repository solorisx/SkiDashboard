import requests
import gzip
import shutil
import os
import logging
import tempfile

from osm.osm_interface import OSM_USER_AGENT

# (connect, read): the read timeout applies between chunks, so long downloads are not cut off.
DOWNLOAD_TIMEOUT = (10, 120)
DOWNLOAD_CHUNK_SIZE = 1024 * 1024

# Get an instance of a logger
logger = logging.getLogger(__name__)


class OSMDownloadError(Exception):
    """The server did not deliver the state file or the OSM file."""


def load_osm():
    """Download the OSM file if it changed; return True if it did. The old files stay on an error."""
    url = "https://www.opensnowmap.org/download/planet_pistes.osm.gz"
    state_url = "https://www.opensnowmap.org/download/planet_pistes-state.txt"
    dest = "planet_pistes-osmium.osm"
    dest_state = "planet_pistes-state.txt"
    updated = False

    # Download the state file
    headers = {"User-Agent": OSM_USER_AGENT}
    state_response = requests.get(state_url, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT)

    logger.debug(f"Working directory: {os.getcwd()}")
    logger.debug(f"Downloading state file from {state_url}")
    logger.debug(f"State file response status code: {state_response.status_code}")
    logger.debug(f"State file response content: {state_response.text}")
    logger.debug(f"Checking if state file exists at {dest_state}: {os.path.exists(dest_state)}")
    logger.debug(f"Checking if OSM file exists at {dest}: {os.path.exists(dest)}")

    if state_response.status_code == 200:
        new_state = state_response.text.strip()
        if os.path.exists(dest_state):
            with open(dest_state, "r") as f:
                current_state = f.read().strip()
        else:
            current_state = None

        # Compare state files

        logger.debug(f"Current state: {current_state}")
        logger.debug(f"New state: {new_state}")

        if current_state != new_state:
            # Download the OSM file
            response = requests.get(url, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT)
            if response.status_code == 200:
                # Work next to the target and swap at the end, so that a failure leaves the old file in place
                with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(dest))) as directory:
                    compressed = os.path.join(directory, "download.gz")
                    extracted = os.path.join(directory, "extracted.osm")
                    with open(compressed, "wb") as f:
                        for chunk in response.iter_content(DOWNLOAD_CHUNK_SIZE):
                            f.write(chunk)

                    # Extract the compressed file
                    with gzip.open(compressed, "rb") as f_in:
                        with open(extracted, "wb") as f_out:
                            shutil.copyfileobj(f_in, f_out)

                    os.replace(extracted, dest)

                # Save the new state file
                with open(dest_state, "w") as f:
                    f.write(new_state)

                updated = True
                logging.info(f"File downloaded and extracted to {dest}, file timestamp {new_state}")
            else:
                raise OSMDownloadError(f"Failed to download file, status code: {response.status_code}")
        else:
            updated = False
            logging.info("File is up to date. No download needed.")
    else:
        raise OSMDownloadError(f"Failed to download state file, status code: {state_response.status_code}")

    return updated

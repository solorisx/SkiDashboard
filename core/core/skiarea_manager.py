from datetime import datetime
import json
import logging
from osm import network_files
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

logger = logging.getLogger("core")


def init_networks(request):
    """
    Creates SkiAreaNetwork instances for each SkiArea.
    """

    if not request.user.is_staff:
        logger.warning("Unauthorized attempt to initialize ski area networks.")
        return

    # Looked up by name only. A network that exists is left alone: its members and price are kept up in the admin.
    # One that is kept in a file is not touched at all
    for name, add in (("Topcard", _add_topcard), ("Tirol Snowcard", _add_tirol_snowcard)):
        if refused := network_files.refusal(name):
            logger.warning(refused)
        else:
            add()

    logger.info("Ski area networks initialized.")


def _add_topcard():
    topcard, created = SkiAreaNetwork.objects.get_or_create(name="Topcard", defaults={"season_pass_price": 1300})
    if not created:
        logger.warning("Topcard network already exists, left alone.")
    else:
        # TODO: use json to load ski areas

        topcard_areas = ["Laax", "Arosa Lenzerheide", "Davos Klosters", "Parsenn", "Jakobshorn", "Rinerhorn", "Madrisa"]
        topcard_addon = ["Titlis", "Adelboden-Lenk", "Jungfrau Ski Region", "Aletsch Arena"]

        for area in topcard_areas:
            try:
                skiareas = SkiArea.objects.filter(name__icontains=area)
                for skiarea in skiareas:
                    member, _ = SkiAreaNetworkMember.objects.get_or_create(
                        member=skiarea,
                        ski_area_network=topcard,
                        defaults={
                            "valid_during": "winter",
                            "valid_from": datetime(2024, 11, 1),
                            "max_days": 365,
                        },
                    )
                    logger.info(f"Added {area} to Topcard network.")
            except SkiArea.DoesNotExist:
                logger.warning(f"Could not find ski area {area}")

        for area in topcard_addon:
            try:
                skiareas = SkiArea.objects.filter(name__icontains=area)
                for skiarea in skiareas:
                    member, _ = SkiAreaNetworkMember.objects.get_or_create(
                        ski_area_network=topcard,
                        member=skiarea,
                        defaults={
                            "valid_during": "winter",
                            "valid_from": datetime(2025, 11, 1),
                            "max_days": 4,
                        },
                    )
                    logger.info(f"Added {area} to Topcard network add-on. ({skiarea.name})")
            except SkiArea.DoesNotExist:
                logger.warning(f"Could not find ski area {area}")


def _add_tirol_snowcard():
    tsc, created = SkiAreaNetwork.objects.get_or_create(name="Tirol Snowcard", defaults={"season_pass_price": 1000})
    if not created:
        logger.warning("Tirol Snowcard network already exists, left alone.")
    else:
        # load tsc.json
        with open("osm/tsc.json", "r") as file:
            tsc_areas = json.load(file)
            for area in tsc_areas.get("elements"):
                try:
                    skiareas = SkiArea.objects.filter(osm_id=area.get("id"))
                    for skiarea in skiareas:
                        member, _ = SkiAreaNetworkMember.objects.get_or_create(
                            ski_area_network=tsc,
                            member=skiarea,
                            defaults={
                                "valid_during": "winter",
                                "valid_from": datetime(2024, 11, 1),
                                "max_days": 365,
                            },
                        )
                        logger.info(f"Added {area} to Tirol Snowcard network.")
                except SkiArea.DoesNotExist:
                    logger.warning(f"Could not find ski area {area}")

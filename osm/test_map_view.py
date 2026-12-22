from unittest import mock

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, MultiPolygon, Point, Polygon
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from osm.models import Node, Piste, PisteSegment, SkiArea, Way, WayNode


def make_piste(osm_id=1, with_segment=False):
    way = Way.objects.create(osm_id=osm_id)
    for seq in range(2):
        node = Node.objects.create(osm_id=osm_id * 10 + seq, geom=Point(7.0 + seq * 0.01, 46.0, srid=4326))
        WayNode.objects.create(way=way, node=node, sequence=seq)
    piste = Piste.objects.create(way=way, piste_type="downhill")
    if with_segment:
        segment = PisteSegment.objects.create(geom=LineString((7.0, 46.0), (7.01, 46.0), srid=4326))
        segment.piste.add(piste)
    return piste


class PisteMapViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user("staff@example.com", "staff@example.com", "pw", is_staff=True)
        cls.user = User.objects.create_user("user@example.com", "user@example.com", "pw")

    def url(self, osm_id):
        return f"/osm/map/{osm_id}/"

    def counts(self):
        return PisteSegment.objects.count(), PisteSegment.piste.through.objects.count()

    def test_non_staff_and_anonymous_redirect_to_admin_login(self):
        piste = make_piste()
        before = self.counts()
        with mock.patch.object(Piste, "generate_segments") as gen:
            resp = self.client.get(self.url(piste.way.osm_id))
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/admin/login/", resp["Location"])
            self.client.force_login(self.user)
            resp = self.client.get(self.url(piste.way.osm_id))
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/admin/login/", resp["Location"])
        gen.assert_not_called()
        self.assertEqual(self.counts(), before)

    def test_staff_without_segments_renders_notice_and_writes_nothing(self):
        piste = make_piste()
        self.client.force_login(self.staff)
        with (
            mock.patch.object(Piste, "generate_segments") as gen,
            mock.patch.object(Piste, "update_geometry") as upd,
        ):
            for _ in range(3):
                resp = self.client.get(self.url(piste.way.osm_id))
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "No segments yet.")
        gen.assert_not_called()
        upd.assert_not_called()
        self.assertEqual(self.counts(), (0, 0))

    def test_staff_with_segments_renders_geojson_and_writes_nothing(self):
        piste = make_piste(with_segment=True)
        before = self.counts()
        self.client.force_login(self.staff)
        with (
            mock.patch.object(Piste, "generate_segments") as gen,
            mock.patch.object(Piste, "update_geometry") as upd,
        ):
            for _ in range(3):
                resp = self.client.get(self.url(piste.way.osm_id))
                self.assertEqual(resp.status_code, 200)
                self.assertNotContains(resp, "No segments yet.")
                self.assertIn("segments_geojson", resp.context)
                self.assertIn("LineString", resp.context["segments_geojson"])
        gen.assert_not_called()
        upd.assert_not_called()
        self.assertEqual(self.counts(), before)

    def test_unknown_osm_id_is_404(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url(999)).status_code, 404)

    def test_way_without_piste_is_404(self):
        way = Way.objects.create(osm_id=5)
        self.client.force_login(self.staff)
        resp = self.client.get(self.url(way.osm_id))
        self.assertEqual(resp.status_code, 404)
        self.assertContains(resp, "No piste found", status_code=404)


class SegmentMapAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user("staff@example.com", "staff@example.com", "pw", is_staff=True)
        cls.user = User.objects.create_user("user@example.com", "user@example.com", "pw")
        square = Polygon(((7, 46), (7.1, 46), (7.1, 46.1), (7, 46.1), (7, 46)), srid=4326)
        cls.area = SkiArea.objects.create(osm_id=424243, name="Segment area", geom=MultiPolygon(square, srid=4326))

    def url(self):
        return reverse("segment_map", args=[self.area.osm_id])

    def test_anonymous_redirects_to_admin_login_without_touching_osm_tables(self):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(self.url())
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/admin/login/", resp["Location"])
        osm_queries = [q["sql"] for q in ctx.captured_queries if "osm_" in q["sql"]]
        self.assertEqual(osm_queries, [])

    def test_non_staff_user_redirects_to_admin_login(self):
        self.client.force_login(self.user)
        resp = self.client.get(self.url())
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/admin/login/", resp["Location"])

    def test_staff_gets_segment_map(self):
        self.client.force_login(self.staff)
        resp = self.client.get(self.url())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["osm_id"], self.area.osm_id)

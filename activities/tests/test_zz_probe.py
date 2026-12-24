from django.test import SimpleTestCase


class BrokenOnPurpose(SimpleTestCase):
    def test_broken_on_purpose(self):
        self.assertEqual(1, 2)

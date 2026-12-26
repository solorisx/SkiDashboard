"""
The admin asks before deleting a user or a ski day with counts.

Django's own list names every related row, and to do that loads each one whole, uploaded files included.
The deletion itself is Django's, unchanged.
"""

from django.utils.text import capfirst


class CountedDeletion:
    """For a ``ModelAdmin``: what the deletion pages show, and who may confirm them."""

    #: ``(label, model, lookup)``: the rows of ``model`` counted, whose ``lookup`` leads to the deleted objects
    counted = ()

    def get_deleted_objects(self, objs, request):
        objs = list(objs)
        pks = [obj.pk for obj in objs]
        counts = {
            label: model._default_manager.filter(**{f"{lookup}__in": pks}).count()
            for label, model, lookup in self.counted
        }
        name = capfirst(self.opts.verbose_name)
        listed = [f"{name}: {obj} ({obj.pk})" for obj in objs] + [
            f"{label}: {count}" for label, count in counts.items()
        ]
        # Django would ask for the right to delete each related model, which counts alone can't check
        perms_needed = set() if request.user.is_superuser else {str(self.opts.verbose_name)}
        return listed, counts, perms_needed, []

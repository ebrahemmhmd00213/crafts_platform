from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError

from support.teams import PERMISSIONS, TEAMS


class Command(BaseCommand):
    help = 'ينشئ فرق الدعم الفني (Groups) ويضبط صلاحيات كل فريق. آمن للتكرار.'

    def handle(self, *args, **options):
        found = {
            p.codename: p
            for p in Permission.objects.filter(
                content_type__app_label='support', codename__in=list(PERMISSIONS),
            )
        }
        missing = set(PERMISSIONS) - set(found)
        if missing:
            raise CommandError(
                'صلاحيات ناقصة: ' + ', '.join(sorted(missing))
                + '. نفّذ makemigrations و migrate الأول.'
            )

        for name, codenames in TEAMS.items():
            group, created = Group.objects.get_or_create(name=name)
            # set() بيطابق صلاحيات الفريق مع الكود بالظبط (أي صلاحية زيادة اتضافت يدويًا بتتشال)
            group.permissions.set([found[codename] for codename in codenames])
            state = 'اتعمل' if created else 'اتحدّث'
            self.stdout.write(f'{name}: {state} ({len(codenames)} صلاحية)')

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase

from apps.accounts.generation import GenerationRejected, account_write, rotate_generation

from .models import CatalogRevision, CurrentCatalog, ExerciseRevision, Modality, Sport
from .services import catalog_snapshot, edit_catalog


def isolated(work):
    try:
        return work()
    finally:
        connections.close_all()


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class CatalogueConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if not CurrentCatalog.objects.exists():
            CurrentCatalog.objects.create(revision=CatalogRevision.objects.create(reason='Concurrency fixture'))
        Sport.objects.get_or_create(slug='strength', defaults={'canonical_name': 'Strength'})

    def test_revisions_publish_in_lock_order_and_history_stays_closed(self):
        one_entered, two_started, release = Event(), Event(), Event()

        def publish(name, first=False):
            sport = Sport.objects.get(slug='strength')
            if not first:
                two_started.set()
            with edit_catalog(name) as edit:
                if first:
                    one_entered.set()
                    if not release.wait(5):
                        raise AssertionError('Timed out waiting to release the publication lock.')
                item = edit.exercise(slug='race-move', sport=sport, modality=Modality.TIMED_HOLD, name=name)
                return item.current_revision.effective_from_revision_id

        with ThreadPoolExecutor(2) as pool:
            one = pool.submit(isolated, lambda: publish('First', first=True))
            try:
                self.assertTrue(one_entered.wait(5))
                two = pool.submit(isolated, lambda: publish('Second'))
                self.assertTrue(two_started.wait(5))
                self.assertFalse(two.done())
            finally:
                release.set()
            first, second = one.result(5), two.result(5)
        older, newer = ExerciseRevision.objects.order_by('effective_from_revision')
        self.assertLess(first, second)
        self.assertEqual(older.effective_to_revision_id, second)
        self.assertIsNone(newer.effective_to_revision_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ExerciseRevision.objects.filter(pk=older.pk).update(name='Rewrite history')
        with catalog_snapshot() as current:
            self.assertEqual(current.pk, second)

    def test_rotation_serializes_before_stale_write_on_another_connection(self):
        user = get_user_model().objects.create_user(username='generation-race')
        generation = str(user.athlete_preference.data_generation)
        writing = Event()

        def write_old():
            writing.set()
            try:
                with account_write(user.pk, generation):
                    return 'entered'
            except GenerationRejected as error:
                return error.code

        with ThreadPoolExecutor(1) as pool:
            with rotate_generation(user.pk):
                future = pool.submit(isolated, write_old)
                self.assertTrue(writing.wait(5))
                self.assertFalse(future.done())
            self.assertEqual(future.result(5), 'data_generation_changed')

    def test_snapshot_holds_writer_until_the_read_finishes(self):
        writing = Event()

        def publish():
            writing.set()
            with edit_catalog('After snapshot') as edit:
                edit.taxon(Sport, 'strength', 'Updated strength')
                return edit.revision.pk

        with ThreadPoolExecutor(1) as pool:
            with catalog_snapshot() as current:
                future = pool.submit(isolated, publish)
                self.assertTrue(writing.wait(5))
                with self.assertRaises(FutureTimeout):
                    future.result(0.1)
                self.assertEqual(Sport.objects.get(slug='strength').canonical_name, 'Strength')
            self.assertGreater(future.result(5), current.pk)

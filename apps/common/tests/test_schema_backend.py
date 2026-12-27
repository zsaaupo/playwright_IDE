from unittest.mock import MagicMock, call, patch

from django.core.exceptions import ImproperlyConfigured
from django.db.backends.postgresql.creation import DatabaseCreation as PostgreSQLCreation
from django.test import SimpleTestCase, override_settings

from eQA_IDE.test_postgresql.base import DatabaseCreation


@override_settings(TEST_SCHEMA="eqa_test_fixture")
class SchemaBackendTests(SimpleTestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.connection.ops.quote_name.side_effect = lambda name: f'"{name}"'
        self.connection.settings_dict = {"NAME": "eqa-dev", "TEST": {"NAME": "eqa-dev"}}
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = ("eqa_test_fixture",)
        self.creation = DatabaseCreation(self.connection)

    def test_only_creates_and_drops_the_disposable_schema(self):
        database = self.creation._create_test_db(verbosity=0, autoclobber=False)
        self.creation._destroy_test_db(database, verbosity=0)

        self.assertEqual(database, "eqa-dev")
        self.assertEqual(self.cursor.execute.call_args_list, [
            call('CREATE SCHEMA "eqa_test_fixture"'),
            call("SELECT current_schema()"),
            call('DROP SCHEMA "eqa_test_fixture" CASCADE'),
        ])
        self.connection.close.assert_called_once()

    def test_kept_database_is_rejected_before_opening_a_cursor(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "Set EQA_TEST_DB_NAME"):
            self.creation.create_test_db(keepdb=True)

        self.connection.cursor.assert_not_called()

    def test_failed_setup_drops_only_the_schema_it_created(self):
        self.cursor.fetchone.return_value = ("public",)

        def create_schema(verbosity, autoclobber, serialize, keepdb):
            return self.creation._create_test_db(verbosity, autoclobber, keepdb)

        with patch.object(PostgreSQLCreation, "create_test_db", side_effect=create_schema):
            with self.assertRaisesMessage(ImproperlyConfigured, "did not select"):
                self.creation.create_test_db(verbosity=0)

        self.cursor.execute.assert_called_with('DROP SCHEMA "eqa_test_fixture" CASCADE')
        self.assertIsNone(self.creation.test_schema)

    def test_parallel_clone_request_cleans_up_without_cloning_the_application_database(self):
        self.creation._create_test_db(verbosity=0, autoclobber=False)

        with self.assertRaisesMessage(ImproperlyConfigured, "Use --parallel 1"):
            self.creation._clone_test_db("1", verbosity=0)

        self.cursor.execute.assert_called_with('DROP SCHEMA "eqa_test_fixture" CASCADE')
        self.assertIsNone(self.creation.test_schema)

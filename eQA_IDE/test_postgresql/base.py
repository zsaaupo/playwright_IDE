"""Reuse Django's PostgreSQL backend with a disposable schema for each test run."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.db.backends.postgresql.base import DatabaseWrapper as PostgreSQLWrapper
from django.db.backends.postgresql.creation import DatabaseCreation as PostgreSQLCreation


class DatabaseCreation(PostgreSQLCreation):
    test_schema = None

    def create_test_db(self, verbosity=1, autoclobber=False, serialize=None, keepdb=False):
        if keepdb:
            raise ImproperlyConfigured("Set EQA_TEST_DB_NAME to use --keepdb with a dedicated test database.")
        try:
            return super().create_test_db(verbosity, autoclobber, serialize, keepdb)
        except BaseException:
            try:
                self._drop_test_schema()
            except DatabaseError:
                self.log(f"Could not clean up PostgreSQL test schema {self.test_schema}.")
            raise

    def _create_test_db(self, verbosity, autoclobber, keepdb=False):
        schema = settings.TEST_SCHEMA
        if verbosity >= 1:
            self.log(f"Creating temporary PostgreSQL test schema {schema}...")
        with self.connection.cursor() as cursor:
            cursor.execute(f"CREATE SCHEMA {self._quote_name(schema)}")
            self.test_schema = schema
            cursor.execute("SELECT current_schema()")
            if cursor.fetchone()[0] != schema:
                raise ImproperlyConfigured("PostgreSQL did not select the isolated eQA test schema.")
        return self._get_test_db_name()

    def _clone_test_db(self, suffix, verbosity, keepdb=False):
        self._drop_test_schema()
        raise ImproperlyConfigured("Use --parallel 1 with a test schema, or set EQA_TEST_DB_NAME.")

    def _destroy_test_db(self, test_database_name, verbosity):
        self._drop_test_schema()

    def _drop_test_schema(self):
        if self.test_schema is None:
            return
        try:
            with self.connection.cursor() as cursor:
                cursor.execute(f"DROP SCHEMA {self._quote_name(self.test_schema)} CASCADE")
            self.test_schema = None
        finally:
            self.connection.close()


class DatabaseWrapper(PostgreSQLWrapper):
    creation_class = DatabaseCreation

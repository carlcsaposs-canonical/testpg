import os
import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

from . import conftest


@pytest.fixture(scope="session")
def regression_test_sources(temporary_session_directory, postgresql_version, clean_up):
    path = temporary_session_directory / "postgresql_upstream_sparse"
    path.mkdir()
    subprocess.run(("git", "init"), cwd=path, check=True)
    subprocess.run(
        ("git", "sparse-checkout", "set", "--sparse-index", "src/test/regress"),
        cwd=path,
        check=True,
    )
    subprocess.run(
        ("git", "remote", "add", "--fetch", "origin", "https://github.com/postgres/postgres.git"),
        cwd=path,
        check=True,
    )
    major, minor = postgresql_version.split(".")
    subprocess.run(("git", "checkout", f"REL_{major}_{minor}"), cwd=path, check=True)

    yield path / "src/test/regress"

    if not clean_up:
        return
    shutil.rmtree(path)


_TESTS_REQUIRING_COPY_FROM = (
    "copy",
    "copyencoding",
    "create_index",
    "create_index_spgist",  # via test_setup
    "create_view",
    "constraints",
    "select",  # via test_setup
    "inherit",  # via test_setup
    "create_am",  # via create_index
    "select_distinct",  # via test_setup
    "select_distinct_on",  # via test_setup
    "subselect",  # via test_setup
    "union",  # via test_setup
    "join",  # via test_setup
    "aggregates",
    "transactions",  # via test_setup
    "portals",  # via test_setup
    "arrays",
    "btree_index",
    "hash_index",
    "brin",  # via create_index
    "tablesample",  # via test_setup
    "groupingsets",  # via test_setup
    "join_hash",  # via test_setup
    "brin_bloom",  # via create_index
    "brin_multi",  # via create_index
    "misc",
    "tidscan",  # via test_setup
    "incremental_sort",  # via test_setup
    "psql",  # via test_setup
    "amutils",  # via create_index
    "select_parallel",  # via test_setup
    "write_parallel",  # via test_setup
    "select_views",  # via create_view
    "portals_p2",  # via test_setup
    "tsearch",
    "window",  # via test_setup
    "jsonb",
    "plancache",  # via test_setup
    "limit",  # via test_setup
    "plpgsql",  # via test_setup
    "prepare",  # via test_setup
    "alter_table",  # via create_index
    "rowtypes",  # via test_setup
    "largeobject",  # Depends on lo_import instead of COPY FROM
    "with",  # via test_setup
    "xml",  # via test_setup
    "explain",  # via test_setup
    "memoize",  # via test_setup
    "stats",  # via test_setup
    "event_trigger",  # via create_am
)
_TESTS_REQUIRING_REGRESS_SO = (
    "type_sanity",
    "opr_sanity",  # via test_setup
    "encoding",
    "create_function_c",
    "create_type",
    "create_view",
    "triggers",
    "lock",
    "alter_generic",
    "misc",
    "misc_functions",
    "foreign_data",
    "indirect_toast",
    "copy2",  # via create_type
    "conversion",
    "compression_pglz",
)


def _skip_tests(*, parallel_schedule: pathlib.Path, tests_to_skip: set[str]):
    """Remove specified tests from parallel_schedule, which selects which tests to run"""
    lines = parallel_schedule.read_text().splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("test:"):
            continue
        tests = line.removeprefix("test: ").split(" ")
        tests = [test for test in tests if test not in tests_to_skip]
        if tests:
            new_line = f"test: {' '.join(tests)}"
        else:
            new_line = ""
        lines[index] = new_line
    parallel_schedule.write_text("\n".join(lines))


@pytest.fixture(scope="function")
def skip_local_file_tests(regression_test_sources, clean_up):
    """Skip PostgreSQL regression tests that depend on the test source code

    Some PostgreSQL regression tests assume that files from the test source code
    (src/test/regress/) are available in the same filesystem that the PostgreSQL server is running
    in. Skip those tests.
    """
    # Modify test_setup. Other regression tests depend on test_setup, so we cannot skip it
    # entirely.
    test_setup_sql = regression_test_sources / "sql/test_setup.sql"
    test_setup_out = regression_test_sources / "expected/test_setup.out"
    test_setup_sql_backup = test_setup_sql.copy(
        test_setup_sql.with_name(f"{test_setup_sql.name}.backup")
    )
    test_setup_out_backup = test_setup_out.copy(
        test_setup_out.with_name(f"{test_setup_out.name}.backup")
    )
    test_setup_sql_data = test_setup_sql.read_text()
    test_setup_out_data = test_setup_out.read_text()
    for name, pattern in {
        # Remove COPY FROM statements
        "COPY FROM": re.compile(
            r"\\set filename :abs_srcdir '/data/[a-z0-9_]+\.data'\n"
            r"COPY [a-z0-9_]+ FROM :'filename';\n"
        ),
        # Remove statements that require regress.so file
        "regress.so": re.compile(r"CREATE FUNCTION binary_coercible[^;]+?AS :'regresslib'[^;]+;\n"),
    }.items():
        statements_sql = re.findall(pattern, test_setup_sql_data)
        statements_out = re.findall(pattern, test_setup_out_data)
        if statements_sql == [] or statements_out == []:
            raise ValueError(
                f"Unable to locate {name} statements in {test_setup_sql} and {test_setup_out}"
            )
        if statements_sql != statements_out:
            raise ValueError(
                f"Unable to safely remove {name} statements from {test_setup_sql} and {test_setup_out}"
            )
        for statement in statements_sql:
            test_setup_sql_data = test_setup_sql_data.replace(statement, "")
            test_setup_out_data = test_setup_out_data.replace(statement, "")
    test_setup_sql.write_text(test_setup_sql_data)
    test_setup_out.write_text(test_setup_out_data)

    parallel_schedule = regression_test_sources / "parallel_schedule"
    parallel_schedule_backup = parallel_schedule.copy(
        parallel_schedule.with_name(f"{parallel_schedule.name}.backup_skiplocal")
    )
    _skip_tests(
        parallel_schedule=parallel_schedule,
        tests_to_skip={*_TESTS_REQUIRING_COPY_FROM, *_TESTS_REQUIRING_REGRESS_SO},
    )

    yield

    if not clean_up:
        return
    test_setup_sql_backup.move(test_setup_sql)
    test_setup_out_backup.move(test_setup_out)
    parallel_schedule_backup.move(parallel_schedule)


@pytest.fixture(scope="function")
def skip_numa_test_on_podman(regression_test_sources, container_engine, clean_up):
    """Skip `numa` regression test if container engine is Podman

    TODO https://www.postgresql.org/message-id/aPDZOxjrmEo_1JRG%40msg.df7cb.de
    """
    if container_engine is not conftest.ContainerEngine.PODMAN:
        yield  # https://github.com/pytest-dev/pytest/blob/67b5a463f2d66060a5190d4c2226c39400ae3a0e/src/_pytest/fixtures.py#L1069
        return

    parallel_schedule = regression_test_sources / "parallel_schedule"
    parallel_schedule_backup = parallel_schedule.copy(
        parallel_schedule.with_name(f"{parallel_schedule.name}.backup_skipnuma")
    )
    _skip_tests(parallel_schedule=parallel_schedule, tests_to_skip={"numa"})

    yield

    if not clean_up:
        return
    parallel_schedule_backup.move(parallel_schedule)


def test_installcheck_image_unmodified(
    container,
    container_engine,
    regression_test_sources,
    skip_local_file_tests,
    skip_numa_test_on_podman,
    workspace,
):
    """Upstream `make installcheck` but skip tests that require changes to container filesystem

    Run upstream PostgreSQL regression tests:
    https://www.postgresql.org/docs/current/regress-run.html

    Run tests outside of the container (tests are executed on container host)

    Some of the regression tests use COPY FROM
    (https://www.postgresql.org/docs/current/sql-copy.html) or regress.so and assume that the tests
    are running in the same filesystem as the PostgreSQL server. Since PostgreSQL is running in a
    container (with a separate filesystem), these tests will fail. Skip these tests so that we can
    test the unmodified PostgreSQL container.
    """
    subprocess.run(
        (
            *container_engine.sudo_prefix,
            container_engine.command_prefix,
            "exec",
            "mypostgres",
            "sh",
            "-c",
            'echo "host all all all scram-sha-256" >> "$PGDATA/pg_hba.conf"',
        ),
        check=True,
    )
    subprocess.run(
        (*container_engine.sudo_prefix, container_engine.command_prefix, "restart", "mypostgres"),
        check=True,
    )
    conftest.wait_until_postgresql_ready(container_engine=container_engine)
    env = os.environ
    env["PGPASSWORD"] = container.password  # Insecure, only acceptable in test environment
    subprocess.run(
        (
            "/usr/lib/postgresql/18/lib/pgxs/src/test/regress/pg_regress",
            "--host",
            "localhost",
            "--user",
            "postgres",
            "--schedule",
            "./parallel_schedule",
            "--outputdir",
            workspace,
        ),
        cwd=regression_test_sources,
        check=True,
        env=env,
    )


@pytest.fixture(scope="function")
def regression_test_sources_symlink(regression_test_sources, clean_up):
    path = pathlib.Path("/tmp/test_rock__regression_test_sources")
    path.symlink_to(regression_test_sources)

    yield path

    if not clean_up:
        return
    path.unlink()


@pytest.fixture(scope="function")
def regression_test_output_symlink(workspace, clean_up):
    path = pathlib.Path("/tmp/test_rock__regression_test_output")
    path.symlink_to(workspace)

    yield path

    if not clean_up:
        return
    path.unlink()


def test_installcheck_full(
    container,
    container_engine,
    regression_test_sources,
    regression_test_sources_symlink,
    regression_test_output_symlink,
    skip_numa_test_on_podman,
    workspace,
):
    subprocess.run(
        (
            *container_engine.sudo_prefix,
            container_engine.command_prefix,
            "exec",
            "mypostgres",
            "sh",
            "-c",
            'echo "host all all all scram-sha-256" >> "$PGDATA/pg_hba.conf"',
        ),
        check=True,
    )
    subprocess.run(
        (*container_engine.sudo_prefix, container_engine.command_prefix, "restart", "mypostgres"),
        check=True,
    )
    # Copy paths on host to container

    data_dir_host = regression_test_sources / "data"
    data_dir_container = pathlib.PurePath(regression_test_sources_symlink, data_dir_host.name)
    # From postgresql-server-dev-* deb package
    regress_so_host = pathlib.Path("/usr/lib/postgresql/18/lib/regress.so")
    regress_so_container = pathlib.PurePath(regress_so_host)

    paths_to_copy: dict[pathlib.Path | None, pathlib.PurePath] = {
        data_dir_host: data_dir_container,
        regress_so_host: regress_so_container,
        None: pathlib.PurePath(regression_test_output_symlink / "results/foo"),
    }
    for host_source, container_destination in paths_to_copy.items():
        # Make parent directories if they don't exist (`docker cp` will fail if parent directories
        # do not exist)
        with tempfile.TemporaryDirectory() as container_root:
            container_root = pathlib.Path(container_root)
            # Example `container_destination`: pathlib.PurePath("/usr/lib/postgresql/18/lib/regress.so")

            # Example: pathlib.PurePath("/usr/lib/postgresql/18/lib")
            innermost_parent = container_destination.parent
            # Example: pathlib.Path("/tmp/tmp65v1v5re/usr/lib/postgresql/18/lib")
            empty_innermost_parent = container_root / innermost_parent.relative_to("/")
            empty_innermost_parent.mkdir(parents=True)
            if not container_destination.is_absolute():
                raise ValueError
            # Example: pathlib.Path("/tmp/tmp65v1v5re/usr")
            outermost_parent_besides_root = container_root / container_destination.parts[1]

            # Example: Copies /tmp/tmp65v1v5re/usr to /usr in container (essentially equivalent to
            # `mkdir --parents /usr/lib/postgresql/18/lib` in container)
            subprocess.run(
                (
                    *container_engine.sudo_prefix,
                    container_engine.command_prefix,
                    "cp",
                    outermost_parent_besides_root,
                    "mypostgres:/",
                ),
                check=True,
            )

        if host_source is None:
            continue
        subprocess.run(
            (
                *container_engine.sudo_prefix,
                container_engine.command_prefix,
                "cp",
                host_source,
                f"mypostgres:{container_destination}",
            ),
            check=True,
        )
    conftest.wait_until_postgresql_ready(container_engine=container_engine)
    env = os.environ
    env["PGPASSWORD"] = container.password  # Insecure, only acceptable in test environment
    subprocess.run(
        (
            "/usr/lib/postgresql/18/lib/pgxs/src/test/regress/pg_regress",
            "--host",
            "localhost",
            "--user",
            "postgres",
            "--schedule",
            "./parallel_schedule",
            "--inputdir",
            regression_test_sources_symlink,
            "--outputdir",
            regression_test_output_symlink,
        ),
        cwd=regression_test_sources,
        check=True,
        env=env,
    )

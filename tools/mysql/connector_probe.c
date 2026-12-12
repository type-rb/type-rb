/* Standalone library qualification only. No compiler or runtime linkage. */
#define _POSIX_C_SOURCE 200809L
#include <mysql.h>
#include <errmsg.h>
#include <openssl/crypto.h>
#include <openssl/ssl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "probe line %d failed: %s\n", __LINE__, #x); exit(1); } } while (0)
static const char *required(const char *key) {
    const char *value = getenv(key);
    CHECK(value && *value);
    return value;
}

static MYSQL *open_session(const char *host, const char *ca, int reject) {
    MYSQL *db = mysql_init(NULL);
    my_bool yes = 1, no = 0;
    unsigned protocol = MYSQL_PROTOCOL_TCP, timeout = 5;
    CHECK(db);
    CHECK(!mysql_options(db, MYSQL_OPT_NONBLOCK, NULL));
    CHECK(!mysql_options(db, MYSQL_OPT_RECONNECT, &no));
    CHECK(!mysql_options(db, MYSQL_OPT_CONNECT_TIMEOUT, &timeout));
    CHECK(!mysql_options(db, MYSQL_OPT_PROTOCOL, &protocol));
    CHECK(!mysql_options(db, MYSQL_OPT_SSL_CA, ca));
    CHECK(!mysql_options(db, MYSQL_OPT_SSL_ENFORCE, &yes));
    CHECK(!mysql_options(db, MYSQL_OPT_SSL_VERIFY_SERVER_CERT, &yes));
    MYSQL *result = mysql_real_connect(db, host, "probe", required("PROBE_PASSWORD"),
                                       "sample", atoi(required("PROBE_PORT")), NULL, 0);
    if (reject) {
        CHECK(!result && mysql_errno(db) == CR_SSL_CONNECTION_ERROR);
        mysql_close(db);
        return NULL;
    }
    if (!result) fprintf(stderr, "connect error %u\n", mysql_errno(db));
    CHECK(result && mysql_get_ssl_cipher(db));
    return db;
}

static MYSQL *connect_db(void) {
    return open_session("127.0.0.1", required("PROBE_CA"), 0);
}

static long scalar(MYSQL *db, const char *sql) {
    CHECK(!mysql_query(db, sql));
    MYSQL_RES *result = mysql_store_result(db);
    CHECK(result && mysql_num_rows(result) == 1 && mysql_num_fields(result) == 1);
    MYSQL_ROW row = mysql_fetch_row(result);
    CHECK(row && row[0]);
    long value = strtol(row[0], NULL, 10);
    mysql_free_result(result);
    return value;
}

static MYSQL_STMT *prepare(MYSQL *db, const char *sql) {
    MYSQL_STMT *stmt = mysql_stmt_init(db);
    CHECK(stmt && !mysql_stmt_prepare(stmt, sql, strlen(sql)));
    return stmt;
}

static void prepared(MYSQL *db) {
    /* Exercise the driver's full parameter count, including zero-length
     * strings that cannot be streamed as long data. Keep large binds off
     * the C stack. A final pass verifies column order with distinct values. */
    enum { columns = 65535 };
    MYSQL_BIND *params = calloc(columns, sizeof(*params));
    MYSQL_BIND *bindings = calloc(columns, sizeof(*bindings));
    int *values = calloc(columns, sizeof(*values));
    char *sql = malloc(7 + 2 * columns);
    CHECK(params && bindings && values && sql);
    memcpy(sql, "SELECT ", 7);
    for (int i = 0; i < columns; i++) {
        sql[7 + 2 * i] = '?';
        sql[8 + 2 * i] = i == columns - 1 ? 0 : ',';
        params[i].buffer_type = MYSQL_TYPE_NULL;
        bindings[i].buffer_type = MYSQL_TYPE_LONG;
        bindings[i].buffer = &values[i];
    }
    MYSQL_STMT *stmt = prepare(db, sql);
    CHECK(mysql_stmt_param_count(stmt) == columns);
    for (int pass = 0; pass < 2; pass++) {
        CHECK(!mysql_stmt_bind_param(stmt, params));
        CHECK(!mysql_stmt_execute(stmt));
        CHECK(!mysql_stmt_store_result(stmt) && mysql_stmt_num_rows(stmt) == 1);
        CHECK(!mysql_stmt_free_result(stmt));
        for (int i = 0; i < columns; i++) {
            params[i].buffer_type = MYSQL_TYPE_STRING;
            params[i].buffer = (void *)"";
        }
    }
    int *input = calloc(columns, sizeof(*input));
    CHECK(input);
    for (int i = 0; i < columns; i++) {
        input[i] = i + 1;
        params[i].buffer_type = MYSQL_TYPE_LONG;
        params[i].buffer = &input[i];
    }
    CHECK(!mysql_stmt_bind_param(stmt, params));
    CHECK(!mysql_stmt_execute(stmt) && mysql_stmt_field_count(stmt) == columns);
    CHECK(!mysql_stmt_bind_result(stmt, bindings));
    CHECK(!mysql_stmt_fetch(stmt));
    for (int i = 0; i < columns; i++) CHECK(values[i] == i + 1);
    CHECK(mysql_stmt_fetch(stmt) == MYSQL_NO_DATA);
    CHECK(!mysql_stmt_close(stmt));
    free(params);
    free(input);
    free(sql);

    for (int early = 0; early < 2; early++) {
        stmt = prepare(db, "SELECT ? UNION ALL SELECT 9 UNION ALL SELECT 11");
        int value = 7;
        MYSQL_BIND param = {0};
        param.buffer_type = MYSQL_TYPE_LONG;
        param.buffer = &value;
        CHECK(!mysql_stmt_bind_param(stmt, &param));
        CHECK(!mysql_stmt_execute(stmt) && !mysql_stmt_bind_result(stmt, bindings));
        CHECK(!mysql_stmt_fetch(stmt) && values[0] == 7);
        if (!early) {
            CHECK(!mysql_stmt_fetch(stmt) && values[0] == 9);
            CHECK(!mysql_stmt_fetch(stmt) && values[0] == 11);
            CHECK(mysql_stmt_fetch(stmt) == MYSQL_NO_DATA);
            CHECK(!mysql_stmt_free_result(stmt));
        }
        /* The statement owns unread rows. Close it exactly once. */
        CHECK(!mysql_stmt_close(stmt));
        CHECK(values[0] == (early ? 7 : 11));
        CHECK(scalar(db, "SELECT 42") == 42);
    }
    free(values);
    free(bindings);
}

static long long milliseconds(void) {
    struct timespec t;
    CHECK(!clock_gettime(CLOCK_MONOTONIC, &t));
    return (long long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

/* Drive the connector's asynchronous interface from one thread. */
static void cancel_write(const char *kind) {
    int transaction = !strcmp(kind, "transaction");
    MYSQL *db = connect_db();
    CHECK(!mysql_query(db, "DELETE FROM effects"));
    if (transaction) CHECK(!mysql_query(db, "START TRANSACTION"));
    MYSQL_STMT *stmt = prepare(db, "INSERT INTO effects VALUES (SLEEP(1))");
    int result = 0, cancelled = 0, cancel_rc = 0, delay = transaction ? 100 : 250;
    long long start = milliseconds();
    int status = mysql_stmt_execute_start(&result, stmt);
    while (status) {
        long long elapsed = milliseconds() - start;
        CHECK(elapsed < 500);
        if (!cancelled && elapsed >= delay) {
            /* The pinned TCP callback returns -1 even after shutdown.
             * Record this separately from completion of the outstanding call. */
            cancel_rc = mariadb_cancel(db);
            cancelled = 1;
        }
        struct pollfd fd = {mysql_get_socket(db), 0, 0};
        if (status & MYSQL_WAIT_READ) fd.events |= POLLIN;
        if (status & MYSQL_WAIT_WRITE) fd.events |= POLLOUT;
        if (status & MYSQL_WAIT_EXCEPT) fd.events |= POLLPRI;
        CHECK(fd.events);
        int ready = poll(&fd, 1, (int)((cancelled ? 500 : delay) - elapsed));
        CHECK(ready >= 0);
        if (!ready) continue;
        int events = 0;
        if (fd.revents & (POLLIN | POLLHUP | POLLERR)) events |= MYSQL_WAIT_READ;
        if (fd.revents & POLLOUT) events |= MYSQL_WAIT_WRITE;
        if (fd.revents & POLLPRI) events |= MYSQL_WAIT_EXCEPT;
        CHECK(events);
        status = mysql_stmt_execute_cont(&result, stmt, events);
    }
    long long elapsed = milliseconds() - start;
    CHECK(cancelled && result && elapsed >= delay && elapsed <= 500);
    if (!strcmp(kind, "query")) CHECK(mysql_stmt_result_metadata(stmt) == NULL);
    unsigned sql_error = mysql_stmt_errno(stmt);
    CHECK(sql_error == CR_SERVER_LOST || sql_error == CR_SERVER_GONE_ERROR);
    mysql_stmt_close(stmt);
    if (transaction) {
        CHECK(mysql_commit(db));
        CHECK(mysql_query(db, "START TRANSACTION"));
    }
    CHECK(mysql_ping(db));
    mysql_close(db);
    struct timespec wait = {1, 100000000};
    CHECK(!nanosleep(&wait, NULL));
    MYSQL *other = connect_db();
    long count = scalar(other, "SELECT COUNT(*) FROM effects");
    CHECK(count >= 0 && count <= (transaction ? 0 : 1));
    printf("%s delay_ms=%d return_ms=%lld rows=%ld cancel_rc=%d error=%u\n",
           kind, delay, elapsed, count, cancel_rc, sql_error);
    mysql_close(other);
}

static void cohort(void) {
    MYSQL *sessions[32];
    unsigned long ids[32];
    for (int i = 0; i < 32; i++) {
        MYSQL *db = sessions[i] = connect_db();
        ids[i] = mysql_thread_id(db);
        for (int j = 0; j < i; j++) CHECK(ids[i] != ids[j]);
        CHECK(!mysql_query(db, "START TRANSACTION"));
        char sql[80];
        snprintf(sql, sizeof(sql), "INSERT INTO isolated VALUES (%d)", i + 1);
        CHECK(!mysql_query(db, sql));
    }
    for (int i = 0; i < 32; i++) {
        CHECK(scalar(sessions[i], "SELECT COUNT(*) FROM isolated") == 1);
        CHECK(scalar(sessions[i], "SELECT id FROM isolated") == i + 1);
    }
    for (int i = 0; i < 32; i++) {
        CHECK(!mysql_rollback(sessions[i]));
        mysql_close(sessions[i]);
    }
    puts("distinct_sessions=32");
}

int main(int argc, char **argv) {
    CHECK(argc == 2);
    CHECK(OPENSSL_init_ssl(OPENSSL_INIT_NO_LOAD_CONFIG, NULL));
    CHECK(!mysql_library_init(0, NULL, NULL));
    const char *mode = argv[1];
    if (!strcmp(mode, "auth")) {
        for (int i = 0; i < 2; i++) {
            MYSQL *db = connect_db();
            CHECK(!mysql_ping(db));
            printf("cipher=%s\n", mysql_get_ssl_cipher(db));
            mysql_close(db);
        }
    } else if (!strcmp(mode, "tls")) {
        open_session("127.0.0.1", required("PROBE_UNTRUSTED_CA"), 1);
        open_session("localhost", required("PROBE_CA"), 1);
    } else if (!strcmp(mode, "closed")) {
        MYSQL *db = connect_db();
        MYSQL_STMT *stmt = prepare(db, "DO 1");
        CHECK(!mysql_stmt_execute(stmt));
        mysql_close(db);
        /* Only the invalidated statement object remains owned by this caller. */
        CHECK(mysql_stmt_execute(stmt) && mysql_stmt_errno(stmt) == CR_SERVER_LOST);
        CHECK(!mysql_stmt_close(stmt));
    } else if (!strcmp(mode, "cohort")) {
        cohort();
    } else if (!strcmp(mode, "exec") || !strcmp(mode, "query") || !strcmp(mode, "transaction")) {
        cancel_write(mode);
    } else {
        MYSQL *db = connect_db();
        if (!strcmp(mode, "prepared")) {
            prepared(db);
        } else if (!strcmp(mode, "disconnect")) {
            MYSQL *control = connect_db();
            char sql[64];
            snprintf(sql, sizeof(sql), "KILL CONNECTION %lu", mysql_thread_id(db));
            CHECK(!mysql_query(control, sql));
            mysql_close(control);
            CHECK(mysql_ping(db) && mysql_query(db, "SELECT 1"));
        } else {
            CHECK(!strcmp(mode, "ping"));
            CHECK(!mysql_ping(db));
        }
        mysql_close(db);
    }
    mysql_library_end();
    return 0;
}

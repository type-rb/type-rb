package application

import (
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func TestReportTransactions(t *testing.T) {
	db := os.Getenv("DATABASE_URL")
	root := typeRBSQLiteTransaction(0, db, 0)
	if root <= 0 {
		t.Fatalf("begin: %d", root)
	}
	defer typeRBSQLiteAbandon(root)

	row := func(scope typeRBInt, sql string, mode typeRBInt) (typeRBInt, typeRBInt) {
		t.Helper()
		shape, result := []typeRBInt{1}, []typeRBInt{-1}
		code := typeRBSQLiteQuery(db, sql, &[]typeRBInt{}, &[]typeRBInt{}, &[]float64{}, &[][]byte{}, mode, 0,
			&shape, &result, &[]float64{0}, &[][]byte{nil}, scope)
		return code, result[0]
	}
	check := func(scope typeRBInt, sql string, mode, want typeRBInt) {
		t.Helper()
		if status, got := row(scope, sql, mode); status != 0 || got != want {
			t.Fatalf("%s: status %d, value %d", sql, status, got)
		}
	}
	check(root, "INSERT INTO reports VALUES (10,'staged') RETURNING id", 1, 10)
	check(0, "SELECT count(*) FROM reports WHERE id=10", 0, 0)
	savepoint := typeRBSQLiteTransaction(1, "", root)
	if savepoint <= 0 {
		t.Fatalf("savepoint: %d", savepoint)
	}
	check(savepoint, "INSERT INTO reports VALUES (11,'discard') RETURNING id", 1, 11)
	if typeRBSQLiteTransaction(2, "", root) != -21 {
		t.Fatal("out-of-order finish")
	}
	if typeRBSQLiteTransaction(3, "", savepoint) != 0 {
		t.Fatal("nested rollback")
	}
	if code, _ := row(savepoint, "SELECT 1", 2); code != -1 {
		t.Fatal("expired scope", code)
	}
	check(root, "SELECT count(*) FROM reports WHERE id=11", 2, 0)
	if code := typeRBSQLiteTransaction(2, "", root); code != 0 {
		t.Fatal("commit", code)
	}
	check(0, "SELECT count(*) FROM reports WHERE id=10", 0, 1)
	func() {
		defer func() {
			if recover() == nil {
				t.Error("expected authored panic")
			}
		}()
		AbortReport()
	}()
	check(0, "SELECT count(*) FROM reports WHERE status='abandoned'", 0, 0)
	if typeRBSQLiteTransaction(2, "", root) != -21 {
		t.Fatal("expired transaction")
	}
}

// Independent Go callers may complete their transactions in any order.
func TestConcurrentReportTransactions(t *testing.T) {
	dir := t.TempDir()
	var handles [2]typeRBInt
	var ready sync.WaitGroup
	start := make(chan struct{})
	var done sync.WaitGroup
	for i, name := range []string{"first.db", "second.db"} {
		ready.Add(1)
		done.Add(1)
		go func() {
			defer done.Done()
			scope := typeRBSQLiteTransaction(0, filepath.Join(dir, name), 0)
			handles[i] = scope
			ready.Done()
			<-start
			if scope <= 0 || typeRBSQLiteTransaction(2, "", scope) != 0 {
				t.Errorf("independent scope %d", scope)
			}
		}()
	}
	ready.Wait()
	close(start)
	done.Wait()
	if handles[0] == handles[1] {
		t.Fatal(handles)
	}
}

func TestReportWriteBatch(t *testing.T) {
	db := os.Getenv("DATABASE_URL")
	changes := []typeRBInt{-1}
	write := func(sql []string, tx bool) typeRBInt {
		return typeRBSQLiteWrite(db, &sql, &[]typeRBInt{0, 0, 0}, &[]typeRBInt{}, &[]typeRBInt{},
			&[]float64{}, &[][]byte{}, tx, 0, &changes)
	}
	statements := []string{"INSERT INTO reports VALUES(50,'written')", "INSERT INTO reports VALUES(50,'duplicate')"}
	if write(statements, true) != 19 || changes[0] != -1 {
		t.Fatal("expected constraint rollback", changes)
	}
	if write(statements, false) != 19 || changes[0] != -1 {
		t.Fatal("expected partial non-transactional write", changes)
	}
	if write([]string{"DELETE FROM reports WHERE id=50", "UPDATE reports SET status=status WHERE id=50"}, true) != 0 || changes[0] != 1 {
		t.Fatal("total changes after commit", changes)
	}
}

func TestQueueHostInputs(t *testing.T) {
	clock := make([]typeRBInt, 2)
	before := time.Now().Unix()
	if !typeRBClock(&clock) || int64(clock[0]) < before || int64(clock[0]) > time.Now().Unix() || clock[1] < 0 || clock[1] >= 1e9 {
		t.Fatal("wall clock", clock)
	}
	out := []string{"stale", "stale"}
	t.Setenv("TZ", "")
	t.Setenv("ZONEINFO", "zones.zip")
	if !typeRBZoneEnvironment(&out) || out[0] != "" || out[1] != "zones.zip" {
		t.Fatal("explicit empty TZ", out)
	}
	if err := os.Unsetenv("TZ"); err != nil {
		t.Fatal(err)
	}
	if typeRBZoneEnvironment(&out) || out[0] != "" {
		t.Fatal("absent TZ", out)
	}
	path := filepath.Join(t.TempDir(), "zone")
	if err := os.WriteFile(path, []byte("abc\x00d"), 0600); err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		offset, length, status typeRBInt
		want                   string
	}{
		{0, -1, 0, "abc\x00d"}, {-2, 2, 0, "\x00d"}, {5, 0, 0, ""}, {4, 2, -2, ""}, {1, -1, -2, ""},
	} {
		if got := typeRBZoneData(path, test.offset, test.length, &out); got != test.status || out[0] != test.want || out[1] != "" {
			t.Fatalf("zone range (%d, %d): status %d, values %q", test.offset, test.length, got, out)
		}
	}
	if err := os.Truncate(path, (10<<20)+1); err != nil {
		t.Fatal(err)
	}
	if typeRBZoneData(path, 0, -1, &out) != -1 || out[0] != "" {
		t.Fatal("whole-file limit", out)
	}
	if typeRBZoneData(path+".missing", 0, -1, &out) <= 0 || out[0] != "" || out[1] == "" {
		t.Fatal("missing file", out)
	}
	for _, length := range []typeRBInt{-1, 0, 1, 65536, 65537} {
		want := int(length)
		if length < 0 || length > 65536 {
			want = 0
		}
		if got := len(typeRBEntropy(length)); got != want {
			t.Fatalf("entropy(%d): got %d bytes, want %d", length, got, want)
		}
	}
}

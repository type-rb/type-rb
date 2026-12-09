package application

import (
	"bytes"
	"os"
	"testing"
)

// The generated bridge receives one kind and value slot per SQLite column.
type queryCells struct {
	kinds, words []typeRBInt
	reals        []float64
	buffers      [][]byte
}

func cells(kinds ...typeRBInt) queryCells {
	n := len(kinds)
	return queryCells{kinds, make([]typeRBInt, n), make([]float64, n), make([][]byte, n)}
}

func query(t *testing.T, sql string, mode, want typeRBInt, in, out *queryCells) {
	t.Helper()
	got := typeRBSQLiteQuery(os.Getenv("DATABASE_URL"), sql, &in.kinds, &in.words, &in.reals, &in.buffers,
		mode, 0, &out.kinds, &out.words, &out.reals, &out.buffers, 0)
	if got != want {
		t.Fatalf("%s: SQLite status %d, want %d", sql, got, want)
	}
}

func TestSQLiteStorageClasses(t *testing.T) {
	in := cells(5, 1, 2, 3, 4, 4)
	in.words[1], in.reals[2] = -42, 2.25
	in.buffers[3] = []byte("月\x00報")
	in.buffers[4] = []byte{0xff, 0, 0x01}
	out := cells(in.kinds...)
	query(t, "SELECT ?, ?, ?, ?, ?, ?", 0, 0, &in, &out)
	if out.kinds[0] != 5 || out.words[1] != -42 || out.reals[2] != 2.25 ||
		!bytes.Equal(out.buffers[3], in.buffers[3]) || !bytes.Equal(out.buffers[4], in.buffers[4]) ||
		out.kinds[5] != 4 || len(out.buffers[5]) != 0 {
		t.Fatal(out)
	}
}

func TestSQLiteFailurePreservesRows(t *testing.T) {
	in, out := cells(), cells(1)
	out.words[0] = -7
	// A wrong RETURNING type or too many rows must roll back the entire write.
	query(t, "UPDATE reports SET status = 'changed' RETURNING status", 1, 20, &in, &out)
	query(t, "INSERT INTO reports (title,status) VALUES ('a','n'),('b','n') RETURNING id", 1, 21, &in, &out)
	query(t, "UPDATE reports SET status = 'changed' RETURNING id", 2, 21, &in, &out)
	query(t, "SELECT 1; SELECT 2", 0, 21, &in, &out)
	query(t, "SELECT 1, 2", 0, 21, &in, &out)
	query(t, "SELECT ?", 0, 21, &in, &out)
	query(t, "SELECT id FROM reports WHERE id = 42", 0, 101, &in, &out)
	if out.words[0] != -7 || out.kinds[0] != 1 {
		t.Fatal("partial output", out)
	}
	query(t, "SELECT count(*) FROM reports WHERE status = 'pending'", 0, 0, &in, &out)
	if out.words[0] != 1 {
		t.Fatal("failed update changed the original report")
	}
	query(t, "SELECT id FROM reports ORDER BY id", 3, 0, &in, &out)
	if len(out.words) != 2 || out.words[1] != 1 {
		t.Fatal("failed insert changed the report set", out)
	}
}

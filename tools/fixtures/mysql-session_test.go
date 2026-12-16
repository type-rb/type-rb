package application

import (
	"os"
	"testing"
	"time"
)

func TestMySQLSource(t *testing.T) {
	for _, src := range []string{
		"mysql://app@db.example:3307/reporting?timeout=2s&allowPublicKeyRetrieval=true",
		"app@tcp(db.example:3307)/reporting?timeout=2s&allowPublicKeyRetrieval=false",
	} {
		cfg := typeRBMySQLConfig(src)
		if cfg == nil || cfg.Timeout != 2*time.Second || cfg.Addr != "db.example:3307" ||
			cfg.User != "app" || cfg.DBName != "reporting" || len(cfg.Params) != 0 {
			t.Fatal("unexpected normalized connection settings")
		}
	}
	for _, src := range []string{
		"mysql:///reporting", "mysql://db.example", "mysql://db.example/a%2Fb",
		"postgres://db.example/reporting", "mysql://db.example/reporting?timeout=invalid",
		"mysql://db.example/reporting?allowPublicKeyRetrieval=maybe",
		"mysql://db.example/reporting?tls=false&tls=true",
		"mysql://db.example/reporting?multiStatements=true",
	} {
		if typeRBMySQLConfig(src) != nil {
			t.Fatal("accepted unsupported source")
		}
	}
}

func TestMySQLScopes(t *testing.T) {
	open := func() typeRBInt {
		id := typeRBMySQLTransaction(0, os.Getenv("DATABASE_URL"), 0)
		if id <= 0 {
			t.Fatal("begin failed")
		}
		return id
	}
	write := func(id typeRBInt) {
		s := typeRBMySQLAcquire(id)
		if s == nil {
			t.Fatal("missing session")
		}
		defer s.Unlock()
		if !s.command("INSERT INTO reports(title) VALUES ('discarded')") {
			t.Fatal("insert failed")
		}
	}
	root := open()
	defer typeRBMySQLAbandon(root)
	nested := typeRBMySQLTransaction(1, "", root)
	if nested <= 0 {
		t.Fatal("savepoint failed")
	}
	defer typeRBMySQLAbandon(nested)
	if typeRBMySQLTransaction(2, "", root) != -21 {
		t.Fatal("parent closed with live child")
	}
	write(nested)
	if typeRBMySQLTransaction(3, "", nested) != 0 || typeRBMySQLTransaction(2, "", root) != 0 {
		t.Fatal("savepoint rollback or parent commit failed")
	}
	if typeRBMySQLTransaction(3, "", root) != -21 || typeRBMySQLTransaction(1, "", nested) != -21 {
		t.Fatal("closed scope reused")
	}
	func() {
		defer func() {
			if recover() != "exit" {
				t.Fatal("missing callback panic")
			}
		}()
		id := open()
		defer typeRBMySQLAbandon(id)
		write(id)
		panic("exit")
	}()
	if len(typeRBMySQLScopes.live) != 0 {
		t.Fatal("transaction handles remain registered")
	}
}

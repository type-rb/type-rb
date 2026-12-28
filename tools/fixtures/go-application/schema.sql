CREATE TABLE branches (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE loans (id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL REFERENCES branches(id), title TEXT NOT NULL, reader TEXT, receipt TEXT NOT NULL);
INSERT INTO branches VALUES (1, 'North'), (2, 'South');
INSERT INTO loans VALUES (1, 1, 'Maps', 'ada', ''), (2, 1, 'Tides', NULL, ''), (3, 2, 'Atlas', 'ada', '');

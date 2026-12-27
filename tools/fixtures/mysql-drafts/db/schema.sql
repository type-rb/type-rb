CREATE TABLE entries (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code VARCHAR(20) NOT NULL UNIQUE,
  email VARCHAR(40) NULL UNIQUE,
  score INT NOT NULL CHECK (score >= 0),
  label VARCHAR(20) NOT NULL DEFAULT 'none'
);
CREATE TRIGGER rename_entry BEFORE UPDATE ON entries FOR EACH ROW
  SET NEW.code = IF(NEW.label = 'rename' AND OLD.label <> 'rename', CONCAT(OLD.code, '2'), NEW.code);

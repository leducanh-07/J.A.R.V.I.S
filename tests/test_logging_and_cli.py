import logging
import main

def test_redaction():
    record=logging.LogRecord('x',20,'',1,'bot12345:ABC key=secret',(),None)
    main.SecretRedactionFilter().filter(record)
    assert 'bot[REDACTED]' in record.msg and 'key=[REDACTED]' in record.msg

def test_logger_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main.configure_logging(False)
    root=logging.getLogger()
    assert any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers)
    assert not any(isinstance(h, logging.StreamHandler) and h.stream is __import__('sys').stdout for h in root.handlers)

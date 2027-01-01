import unittest
from byteflow.embedded_browser_policy import web_url, safe_runtime

class PolicyTest(unittest.TestCase):
    def test_explicit_web(self):
        self.assertEqual(web_url("https://example.com/docs"),"https://example.com/docs")
        self.assertEqual(web_url("http://127.0.0.1:8000/"),"http://127.0.0.1:8000/")
        self.assertEqual(web_url("example.com",user_entry=True),"https://example.com")
    def test_forbidden_schemes(self):
        for url in ("file:///etc/passwd","javascript:alert(1)","data:text/html,hi","mailto:a@example.com","qrc:///foo"):
            self.assertIsNone(web_url(url,user_entry=True),url)
    def test_malformed_credential_urls(self):
        for url in ("https://u:p@example.com","https://example.com:bad","https://example.com\\x","https://example.com/a b","https://example.com\nfoo"):
            self.assertIsNone(web_url(url,user_entry=True),url)
    def test_no_engine_override(self):
        self.assertTrue(safe_runtime({}))
        for key in ("QTWEBENGINE_REMOTE_DEBUGGING","QTWEBENGINE_DISABLE_SANDBOX","QTWEBENGINE_CHROMIUM_FLAGS"):
            self.assertFalse(safe_runtime({key:"1"}))

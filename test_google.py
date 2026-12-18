"""Pruebas de la integración con Google Cloud. NO llaman a ningún servicio real: requests y la autenticación están simuladas."""
import json, os, tempfile, unittest
from unittest import mock

import requests
import gcloud_service as gs
from tests.test_business import BusinessBase, TEST_URL  # noqa: F401  (reutiliza datos base)

SECRET_MARK = "SUPER-SECRETO-NO-MOSTRAR"


class FakeResp:
    def __init__(self, status=200, data=None): self.status_code, self._d = status, data or {}
    def json(self): return self._d


def ok_resp(text='{"category":"Redes","priority":"Alta","area":"Soporte TI","reason":"Habla de wifi"}'):
    return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}], "usageMetadata": {"promptTokenCount": 40, "candidatesTokenCount": 12}})


class ServiceUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False); self.tmp.write("{}"); self.tmp.close()
        self.env = dict(GCP_ML_ENABLED="true", GCP_PROJECT_ID="ecosoporte-demo", GCP_LOCATION="us-central1", VERTEX_MODEL="modelo-de-prueba",
                        GOOGLE_APPLICATION_CREDENTIALS=self.tmp.name, VERTEX_DAILY_LIMIT="3")
        self.p = mock.patch.dict(os.environ, self.env, clear=False); self.p.start()
        self.tok = mock.patch.object(gs, "_token", return_value="tok"); self.tok.start()
        gs.set_usage_store(gs.MemoryUsage()); gs.reset_cache()

    def tearDown(self):
        self.p.stop(); self.tok.stop(); os.unlink(self.tmp.name)

    def test_disabled_by_default(self):
        with mock.patch.dict(os.environ, {"GCP_ML_ENABLED": ""}):
            self.assertEqual(gs.status()["state"], "desactivada"); self.assertFalse(gs.is_ready())
            with self.assertRaises(gs.MLUnavailable): gs.generate("hola")

    def test_missing_vars_reported_by_name_only(self):
        with mock.patch.dict(os.environ, {"VERTEX_MODEL": "", "GCP_PROJECT_ID": "Nombre con espacios"}):
            st = gs.status(); self.assertEqual(st["state"], "incompleta")
            text = " ".join(st["problems"]); self.assertIn("VERTEX_MODEL", text); self.assertIn("ID de proyecto", text)
        with mock.patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": "/no/existe.json"}):
            self.assertIn("no existe", " ".join(gs.problems()))

    def test_generate_success_counts_usage_and_builds_request(self):
        with mock.patch("requests.post", return_value=ok_resp("OK")) as post:
            r = gs.generate("Responde OK", json_output=True, max_tokens=5)
        self.assertEqual(r["text"], "OK"); self.assertEqual(r["output_tokens"], 12); self.assertEqual(gs.usage_today(), 1)
        url = post.call_args.args[0]; body = post.call_args.kwargs["json"]
        self.assertIn("us-central1-aiplatform.googleapis.com", url); self.assertIn("projects/ecosoporte-demo", url); self.assertTrue(url.endswith("modelo-de-prueba:generateContent"))
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], 5); self.assertEqual(post.call_args.kwargs["timeout"], 20)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer tok")

    def test_daily_limit_blocks_before_calling(self):
        with mock.patch("requests.post", return_value=ok_resp("OK")) as post:
            for _ in range(3): gs.generate("x")
            with self.assertRaises(gs.MLError) as cm: gs.generate("x")
        self.assertEqual(cm.exception.code, "daily_limit"); self.assertEqual(post.call_count, 3)

    def test_http_errors_are_safe_and_never_echo_body(self):
        for status, code in ((403, "permission"), (404, "not_found"), (429, "quota"), (400, "bad_request"), (500, "server")):
            gs.set_usage_store(gs.MemoryUsage())
            with mock.patch("requests.post", return_value=FakeResp(status, {"error": {"message": SECRET_MARK}})):
                with self.assertRaises(gs.MLError) as cm: gs.generate("texto privado del cliente")
            self.assertEqual(cm.exception.code, code); self.assertNotIn(SECRET_MARK, cm.exception.message)
            self.assertNotIn("privado", cm.exception.message)
        for exc, code in ((requests.Timeout(), "timeout"), (requests.ConnectionError(), "network")):
            with mock.patch("requests.post", side_effect=exc):
                with self.assertRaises(gs.MLError) as cm: gs.generate("x")
            self.assertEqual(cm.exception.code, code)

    def test_503_retries_once(self):
        with mock.patch("time.sleep"), mock.patch("requests.post", side_effect=[FakeResp(503), ok_resp("OK")]) as post:
            self.assertEqual(gs.generate("x")["text"], "OK")
        self.assertEqual(post.call_count, 2)

    def test_empty_or_blocked_response(self):
        with mock.patch("requests.post", return_value=FakeResp(200, {"candidates": [{"finishReason": "SAFETY"}]})):
            with self.assertRaises(gs.MLError) as cm: gs.generate("x")
        self.assertEqual(cm.exception.code, "empty")

    def test_connection_check_free_never_calls_model(self):
        with mock.patch.object(gs, "_credentials"), mock.patch("requests.get", return_value=FakeResp(200, {"state": "ENABLED"})), \
             mock.patch("requests.post") as post:
            res = gs.check_connection(call_model=False)
        post.assert_not_called(); self.assertTrue(all(r["ok"] for r in res)); self.assertEqual(gs.usage_today(), 0)

    def test_connection_check_handles_missing_optional_permission_and_disabled_api(self):
        with mock.patch.object(gs, "_credentials"), mock.patch("requests.get", return_value=FakeResp(403)):
            res = gs.check_connection()
        api = [r for r in res if "API" in r["name"]][0]; self.assertIsNone(api["ok"]); self.assertIn("opcional", api["detail"])
        with mock.patch.object(gs, "_credentials"), mock.patch("requests.get", return_value=FakeResp(200, {"state": "DISABLED"})):
            api = [r for r in gs.check_connection() if "API" in r["name"]][0]
        self.assertFalse(api["ok"])

    def test_credentials_validation_without_leaking_content(self):
        for content, expect in (("no es json", "JSON válido"), (json.dumps({"type": "authorized_user", "k": SECRET_MARK}), "cuenta de servicio"),
                                (json.dumps({"type": "service_account", "project_id": "otro-proyecto-ajeno", "private_key": SECRET_MARK}), "otro proyecto")):
            open(self.tmp.name, "w").write(content); gs.reset_cache()
            with mock.patch.object(gs, "_token", wraps=None) as _: pass
            self.tok.stop()
            try:
                with self.assertRaises(gs.MLError) as cm: gs._token(gs.config())
            finally:
                self.tok.start()
            self.assertIn(expect, cm.exception.message); self.assertNotIn(SECRET_MARK, cm.exception.message)

    def test_redact_pii(self):
        t = gs.redact_pii("Escríbeme a ana.perez@empresa.co o al 300 123 4567, NIT 900123456-7, ip 192.168.0.10, https://x.com/a?b=1 equipo 12")
        for leaked in ("ana.perez", "300 123", "900123456", "192.168", "x.com"): self.assertNotIn(leaked, t)
        self.assertIn("equipo 12", t)


class RetiredIntegrationPages(BusinessBase):
    def test_google_routes_and_menu_are_removed(self):
        self.login(1)
        self.assertEqual(self.client.get("/integraciones/google").status_code, 404)
        self.assertEqual(self.client.post("/integraciones/google/probar").status_code, 404)
        self.assertEqual(self.client.post("/integraciones/google/autorizacion").status_code, 404)
        with mock.patch("requests.post") as post:
            self.assertEqual(self.client.post("/estadisticas", data={"accion": "vertex"}).status_code, 405)
            page = self.client.get("/estadisticas").get_data(as_text=True)
            post.assert_not_called()
        self.assertNotIn("Google Cloud (IA)", page)
        self.assertNotIn("Vertex AI", page)


if __name__ == "__main__":
    unittest.main()


class BillingDiagnostic(unittest.TestCase):
    def test_billing_error_is_classified_without_echoing_body(self):
        class R:
            status_code = 403; headers = {}
            def json(self): return {"error": {"status": "PERMISSION_DENIED", "message": "This API method requires billing to be enabled."}}
        with self.assertRaises(gs.MLError) as cm:
            gs._check_http(R())
        self.assertEqual(cm.exception.code, "billing")
        self.assertNotIn("requires billing to be enabled", str(cm.exception))

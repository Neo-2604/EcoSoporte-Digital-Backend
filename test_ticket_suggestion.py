from tests.test_business import BusinessBase


class TicketSuggestionTests(BusinessBase):
    def test_suggestion_requires_helpdesk_role(self):
        for uid in (4, 5):
            self.login(uid)
            self.assertNotIn("Sugerir clasificación", self.client.get("/tickets/new").get_data(as_text=True))
            self.assertEqual(self.client.post("/tickets/suggest", data={"title": "Impresora"}).status_code, 403)
        self.login(3)
        self.assertIn("Sugerir clasificación", self.client.get("/tickets/new").get_data(as_text=True))
        self.assertEqual(self.client.post("/tickets/suggest").status_code, 400)
        response = self.client.post("/tickets/suggest", data={"title": "Impresora", "company_id": "abc"})
        self.assertEqual(response.status_code, 400)

    def test_suggestion_uses_only_selected_company_without_creating_tickets(self):
        self.sql("""
            INSERT INTO tickets (title, description, category, priority, area, created_by, company_id)
            SELECT 'Impresora bloqueada ' || n, 'Impresora imprime en blanco', 'Periféricos', 'Alta', 'Infraestructura', 5, 1
            FROM generate_series(1,30) AS n
        """)
        self.login(3)
        for other_company in ("2", ""):
            response = self.client.post("/tickets/suggest", data={"title": "Impresora imprime en blanco", "company_id": other_company})
            self.assertFalse(response.get_json()["ready"])

        response = self.client.post("/tickets/suggest", data={"title": "Impresora imprime en blanco", "company_id": "1"})
        result = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(result["ready"])
        self.assertEqual((result["category"], result["priority"], result["area"]), ("Periféricos", "Alta", "Infraestructura"))
        self.assertIn("impresora", result["terms"])
        self.assertNotIn("similar", result)
        self.assertEqual(self.sql("SELECT count(*) n FROM tickets")[0]["n"], 30)

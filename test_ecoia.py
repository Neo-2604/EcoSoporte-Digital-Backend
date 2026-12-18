import sqlite3
import unittest
from unittest.mock import patch

import requests
import app


class Store:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE users(id,active,role,company_id,name,email,area);
            INSERT INTO users VALUES(1,1,'Usuario',10,'Ana','a@x','Cliente'),
                                    (2,1,'Técnico',NULL,'Luis','l@x','Redes'),
                                    (3,1,'Usuario',NULL,'Eva','e@x','Cliente');
            CREATE TABLE tickets(id INTEGER,created_at,updated_at,status,priority,company_id,assigned_to);
            INSERT INTO tickets VALUES(7,'2026-01-01',2,'Abierto','Alta',10,NULL),
                                      (8,'2026-02-01',1,'Cerrado','Baja',11,2);
        """)

    def execute(self, sql, args=()):
        return self.db.execute(sql.replace("%s", "?"), args)


class EcoTests(unittest.TestCase):
    def setUp(self):
        store = Store()
        self.addCleanup(store.db.close)
        self.enterContext(patch.object(app, '_schema_ready', True))
        self.enterContext(patch.object(app, 'db', return_value=store))
        self.enterContext(patch.dict(app.app.config, TESTING=True, SECRET_KEY='test'))
        self.client = app.app.test_client()
        self.post = self.enterContext(patch('ecoia.requests.post'))

    def login(self, uid):
        with self.client.session_transaction() as s:
            s['user_id'] = uid

    def query(self, msg):
        return self.client.post('/ecoia/consulta', json={'message': msg})

    def test_access(self):
        self.assertEqual(self.query('Mis tickets').status_code, 302)
        self.login(1)
        self.assertEqual(self.client.get('/ecoia').status_code, 200)
        self.assertEqual(self.query(' ').status_code, 400)

    def test_scope(self):
        for uid, codes in [(1,['TCK-2026-0007']), (2,['TCK-2026-0008']), (3,[])]:
            self.login(uid)
            self.assertEqual([t['code'] for t in self.query('Mis tickets').json['tickets']], codes)
        self.login(1)
        for code in ['#8', 'TCK-2025-0007']:
            self.assertEqual(self.query(code).json['tickets'], [])
        self.assertEqual(len(self.query('TCK-2026-0007').json['tickets']), 1)
        self.post.assert_not_called()

    def test_model(self):
        self.login(1)
        self.post.return_value.json.return_value = {'message': {'content': 'Ayuda'}}
        self.assertEqual(self.query('Mi equipo va lento').json['answer'], 'Ayuda')
        self.post.side_effect = requests.Timeout()
        self.assertEqual(self.query('Sin conexión').status_code, 503)
        self.assertEqual(self.query('Mis tickets').status_code, 200)

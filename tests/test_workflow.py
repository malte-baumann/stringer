import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stringer import create_app
from tests.oidc_provider import AUTH_CONFIG, TestProvider, begin_login


class StringingWorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.deliveries = []
        provider = TestProvider()
        self.enterContext(patch("requests.sessions.Session.send", side_effect=provider.send))
        self.app = create_app({
            **AUTH_CONFIG,
            "TESTING": True,
            "DATABASE": Path(directory.name) / "stringer.sqlite",
            "SECRET_KEY": "test-key",
            "SESSION_COOKIE_SECURE": False,
            "PUBLIC_ORIGIN": "http://localhost",
            "SEND_PICKUP_EMAIL": self.deliveries.append,
        })
        self.browser = self.app.test_client()
        self.owner = self.app.test_client()

    def submit(self, browser, page, action, fields=None, follow=True):
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
        self.assertIsNotNone(csrf)
        submission = re.search(r'name="submission_key" value="([^"]+)"', page.get_data(as_text=True))
        form = {"csrf_token": csrf[1]}
        if submission:
            form["submission_key"] = submission[1]
        return browser.post(action, data={**form, **(fields or {})}, follow_redirects=follow)

    def sign_in(self):
        self.assertEqual(self.browser.get("/").status_code, 303)
        _, callback = begin_login(self.browser)
        return self.browser.get(callback, follow_redirects=True)

    def add_job(self, first="Mia", last="Meyer", **fields):
        return self.submit(
            self.browser, self.browser.get("/jobs/new"), "/jobs/new",
            {"first_name": first, "last_name": last, **fields},
        )

    def test_receive_and_identify_rackets_in_priority_order(self):
        self.sign_in()
        first = self.add_job()
        second = self.add_job(tension="11 kg", priority="1")
        third = self.add_job("Sam", "Meyer", tension="10,5", priority="1")
        for number, response in enumerate((first, second, third), 1):
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"Auftrag #{number}", response.get_data(as_text=True))
        queue = self.browser.get("/").get_data(as_text=True)
        self.assertLess(queue.index("Auftrag #2"), queue.index("Auftrag #3"))
        self.assertLess(queue.index("Auftrag #3"), queue.index("Auftrag #1"))
        self.assertIn("Mia Meyer", queue)
        self.assertIn("11 kg", queue)
        self.assertIn("10,5 Kg", queue)
        self.assertNotIn("11 kg kg", queue)
        self.assertIn("Besaitungshärte offen", queue)
        self.assertIn("Mia Meyer", self.browser.get("/jobs/new").get_data(as_text=True))

    def test_multiple_rackets_share_one_order_progress_status_link_and_total(self):
        self.app.config["PAYPAL_USERNAME"] = "ClubStringer"
        self.sign_in()
        self.add_job("Sam", "Meyer")
        self.set_price("Vereinssaite", "21,00")
        form = self.browser.get("/jobs/new")
        fields = {
            "first_name": "Mia", "last_name": "Meyer", "racket_count": "2", "priority": "1",
            "child": "1", "tension": "10", "string_id_2": "1", "tension_2": "11", "charge_2": "19,50",
        }
        invalid = self.submit(self.browser, form, "/jobs/new", {**fields, "charge_2": "-1"})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("Schläger 2:", invalid.get_data(as_text=True))
        self.assertIn('name="tension_2" value="11"', invalid.get_data(as_text=True))
        self.assertNotIn("Auftrag #2", self.browser.get("/").get_data(as_text=True))

        job = self.submit(self.browser, invalid, "/jobs/new", fields)
        self.assertEqual(job.request.path, "/jobs/2")
        self.assertIn("34,50 €", job.get_data(as_text=True))
        repeated = self.submit(self.browser, invalid, "/jobs/new", fields)
        self.assertEqual(repeated.request.path, "/jobs/2")
        self.assertEqual(self.browser.get("/jobs/3").status_code, 404)
        queue = self.browser.get("/").get_data(as_text=True)
        self.assertLess(queue.index("Auftrag #2"), queue.index("Auftrag #1"))
        self.assertIn("0/2 besaitet", queue)

        link = self.owner_link(job)
        owner_page = self.owner.get(link)
        self.assertIn("Schläger 1", owner_page.get_data(as_text=True))
        self.assertIn("Schläger 2", owner_page.get_data(as_text=True))
        self.assertIn("34,50 €", owner_page.get_data(as_text=True))
        self.assertIn("https://paypal.me/ClubStringer/34.50", owner_page.get_data(as_text=True))
        self.submit(self.owner, owner_page, link, {"email": "mia@example.com"})

        self.assertEqual(self.submit(self.browser, job, "/jobs/2/ready").status_code, 409)
        self.submit(self.browser, job, "/jobs/2/rackets/1/ready")
        self.assertIn("1/2 besaitet", self.browser.get("/").get_data(as_text=True))
        partial = self.owner.get(link).get_data(as_text=True)
        self.assertRegex(partial, r"Schläger 1</strong>\s*<span[^>]*>Besaitet")
        self.assertRegex(partial, r"Schläger 2</strong>\s*<span[^>]*>Zu besaiten")
        self.assertIn("Angenommen</h1>", partial)
        self.assertEqual(self.deliveries, [])
        self.assertIn("1 Schläger", self.browser.get("/history").get_data(as_text=True))

        self.submit(self.browser, job, "/jobs/2/rackets/2/ready")
        self.submit(self.browser, job, "/jobs/2/rackets/2/ready")
        self.assertEqual(len(self.deliveries), 1)
        self.assertEqual(self.deliveries[0]["Subject"], "Deine Schläger sind fertig bespannt.")
        self.assertIn("Abholbereit</h1>", self.owner.get(link).get_data(as_text=True))
        self.assertIn("2/2 besaitet", self.browser.get("/").get_data(as_text=True))
        self.assertIn("2 Schläger", self.browser.get("/history").get_data(as_text=True))

        self.assertEqual(self.submit(self.browser, job, "/jobs/2/return").status_code, 409)
        self.submit(self.browser, job, "/jobs/2/pay")
        self.assertIn(">bezahlt<", self.owner.get(link).get_data(as_text=True))
        self.submit(self.browser, job, "/jobs/2/return")
        self.assertEqual(self.owner.get(link).status_code, 410)
        self.assertNotIn("Auftrag #2", self.browser.get("/").get_data(as_text=True))
        statement = self.browser.get("/purchases").get_data(as_text=True)
        self.assertIn("34,50 €", statement)
        self.assertEqual(statement.count("Auftrag #2"), 1)

    def test_multi_racket_order_displays_total_when_all_charges_are_known(self):
        self.app.config["PAYPAL_USERNAME"] = "ClubStringer"
        self.sign_in()
        job = self.add_job(racket_count="2", child="1")
        link = self.owner_link(job)
        public = self.owner.get(link).get_data(as_text=True)
        self.assertIn("Gesamtbetrag</strong> Offen", public)
        self.assertNotIn("Mit PayPal bezahlen", public)

        edit_url = "/jobs/1/edit"
        edit = self.browser.get(edit_url)
        self.assertIn('name="charge_2"', edit.get_data(as_text=True))
        revised = self.submit(self.browser, edit, edit_url, {
            "first_name": "Mia", "last_name": "Meyer", "child": "1", "charge_2": "20,00",
        })
        self.assertIn("35,00\u00a0€", revised.get_data(as_text=True))
        self.assertIn("https://paypal.me/ClubStringer/35.00", self.owner.get(link).get_data(as_text=True))

    def owner_link(self, response):
        match = re.search(r'data-copy-link="http://localhost(/owner/[^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match)
        return match[1]

    def test_owner_gets_one_pickup_email_and_link_expires_on_return(self):
        self.sign_in()
        first = self.add_job()
        second = self.add_job("Sam", "PrivateSurname", tension="private tension", priority="1")
        link = self.owner_link(first)
        other_link = self.owner_link(second)
        self.assertNotEqual(link, other_link)
        first_page = self.owner.get(link)
        self.assertIn("Mia", first_page.get_data(as_text=True))
        self.assertIn('lang="de"', first_page.get_data(as_text=True))
        other_page = self.owner.get(other_link).get_data(as_text=True)
        self.assertIn("Sam", other_page)
        self.assertNotIn("PrivateSurname", other_page)
        self.assertNotIn("private tension", other_page)
        self.assertNotIn("Auftrag #2", other_page)
        qr = self.browser.get("/jobs/1/qr")
        self.assertEqual(qr.mimetype, "image/svg+xml")
        self.assertTrue(qr.data.startswith(b"<svg"))
        self.assertEqual(self.owner.get("/jobs/1/qr").status_code, 303)
        response = self.submit(self.owner, first_page, link, {"email": "mia@example.com"})
        self.assertIn("Du erhältst eine E-Mail", response.get_data(as_text=True))
        self.assertEqual(self.deliveries, [])
        self.submit(self.owner, first_page, link, {"email": "another@example.com"})
        self.submit(self.browser, first, "/jobs/1/ready")
        self.submit(self.browser, first, "/jobs/1/ready")
        self.assertEqual(len(self.deliveries), 1)
        self.assertEqual(self.deliveries[0]["To"], "mia@example.com")
        self.assertIn("Dein Schläger ist fertig bespannt.", self.deliveries[0].get_body().get_content())
        ready = self.owner.get(link)
        self.assertIn("Abholbereit", ready.get_data(as_text=True))
        self.assertNotIn('name="email"', ready.get_data(as_text=True))
        self.assertIn("Auftrag #1", self.browser.get("/").get_data(as_text=True))
        self.submit(self.browser, first, "/jobs/1/pay")
        self.submit(self.browser, first, "/jobs/1/return")
        self.assertEqual(self.owner.get(link).status_code, 410)
        self.assertNotIn("Mia", self.owner.get(link).get_data(as_text=True))
        self.assertNotIn("Auftrag #1", self.browser.get("/").get_data(as_text=True))
        self.assertIn("Auftrag #1", self.browser.get("/history").get_data(as_text=True))
        self.assertEqual(self.owner.get(other_link).status_code, 200)

    def test_payment_before_or_after_stringing_is_required_for_pickup(self):
        self.sign_in()
        received = self.add_job()
        self.assertIn("Unbezahlt", received.get_data(as_text=True))
        paid = self.submit(self.browser, received, "/jobs/1/pay")
        self.assertIn(">Bezahlt<", paid.get_data(as_text=True))
        self.assertIn(">Bezahlt<", self.browser.get("/").get_data(as_text=True))
        self.assertEqual(self.submit(self.browser, received, "/jobs/1/return").status_code, 409)

        ready = self.submit(self.browser, paid, "/jobs/1/ready")
        self.assertIn(">Bezahlt<", ready.get_data(as_text=True))
        self.assertEqual(self.submit(self.browser, ready, "/jobs/1/return").status_code, 200)

        second = self.add_job("Sam", "Meyer")
        link = self.owner_link(second)
        ready = self.submit(self.browser, second, "/jobs/2/ready")
        blocked = self.submit(self.browser, ready, "/jobs/2/return")
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("Erfasse zuerst die Zahlung.", blocked.get_data(as_text=True))
        self.assertEqual(self.owner.get(link).status_code, 200)

        paid = self.submit(self.browser, ready, "/jobs/2/pay")
        self.assertIn(">Bezahlt<", paid.get_data(as_text=True))
        self.assertIn(">bezahlt<", self.owner.get(link).get_data(as_text=True))
        self.assertEqual(self.submit(self.browser, ready, "/jobs/2/pay").status_code, 200)
        self.assertEqual(self.submit(self.browser, paid, "/jobs/2/return").status_code, 200)
        self.assertEqual(self.submit(self.browser, paid, "/jobs/2/pay").status_code, 409)
        self.assertEqual(self.owner.get(link).status_code, 410)

    def test_existing_database_keeps_returned_jobs_without_assuming_payment(self):
        import sqlite3

        self.sign_in()
        self.add_job()
        with sqlite3.connect(self.app.config["DATABASE"]) as database:
            database.execute("DROP TABLE job_rackets")
            database.execute("ALTER TABLE jobs DROP COLUMN paid_at")
            database.execute(
                "UPDATE jobs SET status = 'returned', ready_at = received_at, returned_at = received_at, "
                "tension = '11 kg', override_cents = 1950"
            )

        self.browser = create_app(dict(self.app.config)).test_client()
        self.sign_in()
        history = self.browser.get("/history").get_data(as_text=True)
        self.assertIn("Auftrag #1", history)
        self.assertIn("Zahlung nicht erfasst", history)
        job = self.browser.get("/jobs/1").get_data(as_text=True)
        self.assertIn("Zahlung nicht erfasst", job)
        self.assertNotIn("Als bezahlt markieren", job)
        self.assertIn("11 kg", job)
        self.assertIn("19,50\u00a0€", self.browser.get("/purchases").get_data(as_text=True))

    def test_owner_paypal_link_uses_final_charge_and_stays_visible_until_paid(self):
        import os
        from unittest.mock import patch

        self.sign_in()
        self.set_price("String A", "20,00")
        job = self.add_job(string_id="1", charge="18,50")
        link = self.owner_link(job)
        config = {key: value for key, value in self.app.config.items() if key != "PAYPAL_USERNAME"}
        alternative = "Alternativ per Wero oder in Bar"

        with patch.dict(os.environ, {"PAYPAL_USERNAME": ""}):
            without_paypal = create_app(config).test_client()
        page = without_paypal.get(link).get_data(as_text=True)
        self.assertNotIn("Mit PayPal bezahlen", page)
        self.assertIn(alternative, page)

        with patch.dict(os.environ, {"PAYPAL_USERNAME": "ClubStringer"}):
            owner = create_app(config).test_client()
        for job_without_amount in (self.add_job(), self.add_job(charge="0")):
            page = owner.get(self.owner_link(job_without_amount)).get_data(as_text=True)
            self.assertNotIn("Mit PayPal bezahlen", page)
            self.assertIn(alternative, page)

        received = owner.get(link).get_data(as_text=True)
        self.assertNotIn(">bezahlt<", received)
        self.assertIn('href="https://paypal.me/ClubStringer/18.50"', received)
        self.assertIn(alternative, received)
        self.assertNotIn("Mit Wero bezahlen", received)
        self.submit(self.browser, job, "/jobs/1/ready")
        self.assertIn("Mit PayPal bezahlen", owner.get(link).get_data(as_text=True))
        self.submit(self.browser, job, "/jobs/1/pay")
        paid = owner.get(link).get_data(as_text=True)
        self.assertIn(">bezahlt<", paid)
        self.assertNotIn("Mit PayPal bezahlen", paid)
        self.assertNotIn(alternative, paid)
        self.submit(self.browser, job, "/jobs/1/return")
        expired = owner.get(link)
        self.assertEqual(expired.status_code, 410)
        self.assertNotIn(">bezahlt<", expired.get_data(as_text=True))
        self.assertNotIn("Mit PayPal bezahlen", expired.get_data(as_text=True))

    def test_paypal_username_must_be_a_handle(self):
        with self.assertRaisesRegex(RuntimeError, "PAYPAL_USERNAME"):
            create_app(dict(self.app.config, PAYPAL_USERNAME="https://paypal.me/ClubStringer"))

    def set_price(self, name, price, number=None):
        action = "/prices" if number is None else f"/prices/{number}"
        return self.submit(
            self.browser, self.browser.get("/prices"), action, {"name": name, "price": price}
        )

    def test_string_prices_child_price_and_override_are_saved_per_job(self):
        self.sign_in()
        self.assertEqual(self.set_price("String A", "17.50").status_code, 200)
        self.assertEqual(self.set_price("String B", "21.00").status_code, 200)
        for option, amount in (("1", "17,50\u00a0€"), ("2", "21,00\u00a0€")):
            job = self.add_job(string_id=option)
            self.assertIn(amount, job.get_data(as_text=True))
            child = self.add_job(string_id=option, child="1")
            self.assertIn("15,00\u00a0€", child.get_data(as_text=True))
        self.assertEqual(self.set_price("String A", "19.00", 1).status_code, 200)
        self.assertIn("17,50\u00a0€", self.browser.get("/jobs/1").get_data(as_text=True))
        self.assertIn("19,00\u00a0€", self.add_job(string_id="1").get_data(as_text=True))

        edit = self.browser.get("/jobs/1/edit")
        updated = self.submit(self.browser, edit, "/jobs/1/edit", {
            "first_name": "Mia", "last_name": "Meyer", "string_id": "1",
            "tension": "10.5 kg", "charge": "18.25",
        })
        self.assertIn("18,25\u00a0€", updated.get_data(as_text=True))
        self.assertIn("10.5 kg", updated.get_data(as_text=True))
        self.assertIn("18,25\u00a0€", self.browser.get("/jobs/1").get_data(as_text=True))

    def test_purchase_totals_follow_calendar_month_and_year(self):
        from datetime import datetime, timezone

        self.app.config["NOW"] = lambda: datetime(2026, 11, 30, 23, 15, tzinfo=timezone.utc)
        self.sign_in()
        for date, amount, note in (
            ("2025-12-31", "80.00", "Last year"),
            ("2026-01-01", "30.00", "Earlier this year"),
            ("2026-11-30", "12.55", "Last month"),
            ("2026-12-01", "20,10", "December purchase"),
            ("2026-12-06", "4.00", ""),
        ):
            response = self.submit(
                self.browser, self.browser.get("/purchases"), "/purchases",
                {"date": date, "amount": amount, "note": note},
            )
            self.assertEqual(response.status_code, 200)
        all_time = self.browser.get("/purchases").get_data(as_text=True)
        year = self.browser.get("/purchases?period=year").get_data(as_text=True)
        month = self.browser.get("/purchases?period=month").get_data(as_text=True)
        self.assertIn("146,65\u00a0€", all_time)
        self.assertIn("Last year", all_time)
        self.assertIn("66,65\u00a0€", year)
        self.assertNotIn("Last year", year)
        self.assertIn("Last month", year)
        self.assertIn("24,10\u00a0€", month)
        self.assertIn("December purchase", month)
        self.assertIn(">01.12.2026</time>", month)
        self.assertNotIn("Last month", month)
        previous_year = self.browser.get("/purchases?year=2025").get_data(as_text=True)
        self.assertIn("80,00\u00a0€", previous_year)
        self.assertIn("Last year", previous_year)
        self.assertNotIn("Earlier this year", previous_year)
        november = self.browser.get("/purchases?year=2026&month=11").get_data(as_text=True)
        self.assertIn("12,55\u00a0€", november)
        self.assertIn("Last month", november)
        self.assertNotIn("December purchase", november)
        self.assertEqual(self.browser.get("/purchases?year=2026&month=13").status_code, 400)

    def test_price_form_can_add_after_invalid_edit_without_overwriting_a_string(self):
        self.sign_in()
        self.set_price("Original", "20.00")
        self.add_job(string_id="1")
        invalid = self.set_price("Original", "invalid", 1)
        self.assertEqual(invalid.status_code, 400)
        add_section = invalid.get_data(as_text=True).split("<h2>Saite hinzufügen</h2>", 1)[1]
        form_opening = re.search(r"<form[^>]+>", add_section)[0]
        action = re.search(r'action="([^"]+)"', form_opening)
        self.assertIsNotNone(action)
        self.submit(self.browser, invalid, action[1], {"name": "New", "price": "15.00"})

        changed = self.set_price("Renamed", "22.00", 1)
        self.assertEqual(changed.status_code, 200)
        page = self.browser.get("/prices").get_data(as_text=True)
        self.assertIn("Original", page)
        self.assertIn("New", page)
        self.assertNotIn("Renamed", page)
        job = self.browser.get("/jobs/1").get_data(as_text=True)
        self.assertIn("Original", job)
        self.assertIn("20,00\u00a0€", job)

    def test_edit_purchase_updates_amount_and_note_in_the_selected_period(self):
        from datetime import datetime, timezone

        self.app.config["NOW"] = lambda: datetime(2026, 12, 8, tzinfo=timezone.utc)
        self.sign_in()
        overview_url = "/purchases?year=2026&month=12"
        report = self.browser.get(overview_url)
        created = self.submit(self.browser, report, overview_url, {
            "date": "2026-12-01", "amount": "18,50", "note": "Alte Notiz",
        }, follow=False)
        self.assertEqual(created.location, overview_url)

        edit_url = "/purchases/1/edit?year=2026&month=12"
        self.assertIn(edit_url.replace("&", "&amp;"), self.browser.get(overview_url).get_data(as_text=True))
        edit = self.browser.get(edit_url)
        self.assertIn('value="18,50"', edit.get_data(as_text=True))
        self.assertIn("Alte Notiz", edit.get_data(as_text=True))
        self.assertEqual(self.owner.get(edit_url).status_code, 303)

        for fields in ({"amount": "-1", "note": "Neu"}, {"amount": "22,75", "note": "x" * 251}):
            self.assertEqual(self.submit(self.browser, edit, edit_url, fields).status_code, 400)
        self.assertIn("18,50\u00a0€", self.browser.get("/purchases").get_data(as_text=True))

        saved = self.submit(self.browser, edit, edit_url, {
            "date": "2025-01-01", "amount": "22,75", "note": "Neue Notiz",
        }, follow=False)
        self.assertEqual(saved.location, overview_url)
        updated = self.browser.get(saved.location).get_data(as_text=True)
        self.assertIn("22,75\u00a0€", updated)
        self.assertIn("-22,75\u00a0€", updated)
        self.assertIn("Neue Notiz", updated)
        self.assertIn(">01.12.2026</time>", updated)
        self.assertNotIn("Alte Notiz", updated)

        self.submit(self.browser, self.browser.get(edit_url), edit_url, {"amount": "22,75", "note": ""})
        self.assertNotIn("Neue Notiz", self.browser.get("/purchases").get_data(as_text=True))

    def test_interrupted_pickup_notification_can_be_reconciled_without_automatic_resend(self):
        from datetime import datetime, timedelta, timezone

        self.sign_in()
        job = self.add_job()
        link = self.owner_link(job)
        self.submit(self.owner, self.owner.get(link), link, {"email": "mia@example.com"})
        now = datetime(2026, 12, 1, 13, tzinfo=timezone.utc)
        self.app.config["NOW"] = lambda: now

        def interrupted(_message):
            raise SystemExit("test interruption")

        self.app.config["SEND_PICKUP_EMAIL"] = interrupted
        with self.assertRaises(SystemExit):
            self.submit(self.browser, job, "/jobs/1/ready")
        self.app.config["SEND_PICKUP_EMAIL"] = self.deliveries.append
        now += timedelta(minutes=10)
        runner = self.app.test_cli_runner()
        self.assertEqual(runner.invoke(args=["deliver-pickup-email"]).exit_code, 0)
        self.assertIn("Der Versand der Abholbenachrichtigung ist unbestätigt.", self.browser.get("/jobs/1").get_data(as_text=True))
        self.assertEqual(self.deliveries, [])
        self.assertEqual(runner.invoke(args=["deliver-pickup-email", "--retry-unconfirmed", "1"]).exit_code, 0)
        runner.invoke(args=["deliver-pickup-email", "--retry-unconfirmed", "1"])
        self.assertEqual(len(self.deliveries), 1)

    def test_submit_with_outdated_price_prompts_for_review(self):
        self.sign_in()
        self.set_price("String A", "17.50")
        intake = self.browser.get("/jobs/new")
        self.set_price("String A", "19.00", 1)
        fields = {"first_name": "Mia", "last_name": "Meyer", "string_id": "1"}
        stale = self.submit(self.browser, intake, "/jobs/new", {**fields, "shown_price": "17.50"})
        self.assertEqual(stale.status_code, 400)
        self.assertIn("Der vorgeschlagene Betrag hat sich geändert.", stale.get_data(as_text=True))
        self.assertNotIn("Auftrag #1", self.browser.get("/").get_data(as_text=True))
        fresh = self.submit(self.browser, stale, "/jobs/new", {**fields, "shown_price": "19.00"})
        self.assertIn("19,00\u00a0€", fresh.get_data(as_text=True))

    def test_repeated_intake_and_purchase_submissions_are_recorded_once(self):
        self.sign_in()
        intake = self.browser.get("/jobs/new")
        fields = {"first_name": "Mia", "last_name": "Meyer"}
        self.assertIn("Auftrag #1", self.submit(self.browser, intake, "/jobs/new", fields).get_data(as_text=True))
        self.assertIn("Auftrag #1", self.submit(self.browser, intake, "/jobs/new", fields).get_data(as_text=True))
        self.assertNotIn("Auftrag #2", self.browser.get("/").get_data(as_text=True))
        self.assertIn("Auftrag #2", self.add_job().get_data(as_text=True))

        purchase = self.browser.get("/purchases")
        spending = {"date": "2026-12-01", "amount": "24.50"}
        self.submit(self.browser, purchase, "/purchases", spending)
        replay = self.submit(self.browser, purchase, "/purchases", spending)
        self.assertIn("24,50\u00a0€", replay.get_data(as_text=True))
        self.assertNotIn("49,00\u00a0€", replay.get_data(as_text=True))

    def test_stringing_history_counts_completed_rackets_per_owner(self):
        from datetime import datetime, timezone

        now = datetime(2026, 11, 30, 21, tzinfo=timezone.utc)
        self.app.config["NOW"] = lambda: now
        self.sign_in()
        first = self.add_job("Éva", "Meyer", tension="11 kg", charge="18.50")
        self.submit(self.browser, first, "/jobs/1/ready")
        self.submit(self.browser, first, "/jobs/1/pay")
        self.submit(self.browser, first, "/jobs/1/return")

        now = datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc)
        second = self.add_job("éva", "meyer")
        third = self.add_job("Éva", "Schmidt", child="1")
        self.add_job("Ongoing", "Job")
        self.submit(self.browser, second, "/jobs/2/ready")
        self.submit(self.browser, third, "/jobs/3/ready")

        self.browser = create_app(dict(self.app.config)).test_client()
        self.sign_in()
        history = self.browser.get("/history").get_data(as_text=True)
        self.assertRegex(history, r"(?i)éva meyer</span>\s*<strong>2 Schläger")
        self.assertRegex(history, r"Éva Schmidt</span>\s*<strong>1 Schläger")
        self.assertIn("Auftrag #1", history)
        self.assertIn("Auftrag #2", history)
        self.assertIn("11 kg", history)
        self.assertIn("18,50\u00a0€", history)
        self.assertNotIn("Ongoing Job", history)

        month = self.browser.get("/history?period=month").get_data(as_text=True)
        self.assertNotIn("Auftrag #1", month)
        self.assertIn("Auftrag #2", month)
        self.assertIn("Auftrag #3", month)
        self.assertRegex(month, r"(?i)éva meyer</span>\s*<strong>1 Schläger")
        previous_month = self.browser.get("/history?year=2026&month=11").get_data(as_text=True)
        self.assertIn("Auftrag #1", previous_month)
        self.assertNotIn("Auftrag #2", previous_month)
        self.assertIn("November 2026", previous_month)

    def test_income_is_visible_before_pickup_and_stays_in_the_payment_period(self):
        from datetime import datetime, timezone

        now = datetime(2025, 12, 31, 21, tzinfo=timezone.utc)
        self.app.config["NOW"] = lambda: now
        self.sign_in()
        self.set_price("String A", "17.55")
        first = self.add_job(string_id="1")
        self.submit(self.browser, first, "/jobs/1/ready")
        self.submit(self.browser, first, "/jobs/1/pay")
        self.submit(self.browser, first, "/jobs/1/return")

        second = self.add_job("Sam", "Meyer", charge="12.25")
        now = datetime(2025, 12, 31, 23, 30, tzinfo=timezone.utc)
        self.assertNotIn("Sam Meyer", self.browser.get("/purchases?period=month").get_data(as_text=True))
        self.submit(self.browser, second, "/jobs/2/pay")
        paid = self.browser.get("/purchases?period=month").get_data(as_text=True)
        self.assertIn("Sam Meyer", paid)
        self.assertIn("12,25\u00a0€", paid)
        self.assertIn("Bezahlt am", paid)
        self.submit(self.browser, second, "/jobs/2/ready")
        self.set_price("String A", "30.00", 1)

        waiting = self.add_job("Waiting", "Owner", child="1")
        self.submit(self.browser, waiting, "/jobs/3/ready")
        unpriced = self.add_job("Unpriced", "Owner")
        self.submit(self.browser, unpriced, "/jobs/4/ready")
        self.submit(self.browser, unpriced, "/jobs/4/pay")
        self.submit(self.browser, unpriced, "/jobs/4/return")
        self.submit(self.browser, self.browser.get("/purchases"), "/purchases", {
            "date": "2026-01-01", "amount": "16.00",
        })

        all_time = self.browser.get("/purchases").get_data(as_text=True)
        self.assertIn("29,80\u00a0€", all_time)
        self.assertIn("17,55\u00a0€", all_time)
        self.assertNotIn("Waiting Owner", all_time)
        self.assertIn("Unpriced Owner", all_time)
        self.assertIn("Betrag fehlt", all_time)
        for period in ("month", "year"):
            report = self.browser.get(f"/purchases?period={period}").get_data(as_text=True)
            self.assertIn("12,25\u00a0€", report)
            self.assertIn("16,00\u00a0€", report)
            self.assertIn("-3,75\u00a0€", report)
            self.assertNotIn("17,55\u00a0€", report)

        detail = self.browser.get("/jobs/4")
        self.submit(self.browser, detail, "/jobs/4/charge", {"charge": "5.00"})
        updated = self.browser.get("/purchases?period=month").get_data(as_text=True)
        self.assertIn("17,25\u00a0€", updated)
        self.assertNotIn("Betrag fehlt", updated)
        self.assertEqual(self.submit(
            self.browser, detail, "/jobs/4/charge", {"charge": "9.50"}
        ).status_code, 409)

        now = datetime(2026, 2, 1, 10, tzinfo=timezone.utc)
        self.submit(self.browser, second, "/jobs/2/return")
        self.submit(self.browser, second, "/jobs/2/return")
        february = self.browser.get("/purchases?period=month").get_data(as_text=True)
        self.assertNotIn("Sam Meyer", february)
        december = self.browser.get("/purchases?year=2025&month=12").get_data(as_text=True)
        self.assertIn("17,55\u00a0€", december)
        self.assertNotIn("Sam Meyer", december)
        self.assertNotIn("Unpriced Owner", december)
        self.assertNotIn("16,00\u00a0€", december)
        january = self.browser.get("/purchases?year=2026&month=1").get_data(as_text=True)
        self.assertIn("17,25\u00a0€", january)
        self.assertIn("Sam Meyer", january)
        year = self.browser.get("/purchases?period=year").get_data(as_text=True)
        self.assertEqual(year.count("Auftrag #2"), 1)
        self.assertIn('datetime="2025-12-31T23:30:00+00:00"', year)

from datetime import date

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.sukoon_pms.models.sukoon_owner_invoice import invoice_period


@tagged('post_install', '-at_install')
@freeze_time('2026-08-01')
class TestOwnerInvoice(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env['res.partner'].create({
            'name': 'Invoice Owner', 'is_property_owner': True})
        cls.other_owner = cls.env['res.partner'].create({
            'name': 'Someone Else', 'is_property_owner': True})
        cls.prop = cls.env['sukoon.property'].create({
            'name': 'Invoice Villa', 'owner_id': cls.owner.id, 'commission_pct': 20})
        cls.other_prop = cls.env['sukoon.property'].create({
            'name': 'Other House', 'owner_id': cls.other_owner.id, 'commission_pct': 10})
        cls.Invoice = cls.env['sukoon.owner.invoice']

    def _res(self, start, end, amount, prop=None, **vals):
        return self.env['sukoon.reservation'].create({
            'property_id': (prop or self.prop).id, 'guest_name': 'Guest',
            'check_in': start, 'check_out': end, 'total_amount': amount, **vals})

    def _july_invoice(self, owner=None):
        return self.Invoice.create({
            'owner_id': (owner or self.owner).id, 'invoice_date': date(2026, 8, 1),
            'date_from': date(2026, 7, 1), 'date_to': date(2026, 7, 31)})

    def test_period(self):
        self.assertEqual(invoice_period(date(2026, 12, 5), 'monthly'),
                         (date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(invoice_period(date(2027, 1, 1), 'quarterly'),
                         (date(2026, 10, 1), date(2026, 12, 31)))
        self.assertEqual(invoice_period(date(2026, 3, 1), 'monthly'),
                         (date(2026, 2, 1), date(2026, 2, 28)))

    def test_lines_and_totals_without_expenses(self):
        self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)               # counts
        self._res(date(2026, 7, 28), date(2026, 8, 3), 500)               # counts (checks in July)
        self._res(date(2026, 7, 10), date(2026, 7, 12), 300, state='cancelled')
        self._res(date(2026, 8, 5), date(2026, 8, 7), 400)                # next period
        self._res(date(2026, 7, 3), date(2026, 7, 5), 999, prop=self.other_prop)
        self.env['sukoon.expense'].create({
            'name': 'Plumber', 'property_id': self.prop.id,
            'amount': 150, 'date': date(2026, 7, 15)})
        inv = self._july_invoice()
        self.assertTrue(inv.name.startswith('INV/'))
        self.assertEqual(inv.booking_count, 2)
        self.assertAlmostEqual(inv.gross, 1500)
        self.assertAlmostEqual(inv.commission, 300)
        self.assertAlmostEqual(inv.net_payout, 1200, msg='Expenses are not deducted')

    def test_booking_is_never_on_two_invoices(self):
        self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)
        first = self._july_invoice()
        second = self._july_invoice()
        self.assertEqual(first.booking_count, 1)
        self.assertEqual(second.booking_count, 0)
        first.action_cancel()
        second.action_refresh_lines()
        self.assertEqual(second.booking_count, 1, 'Cancelling frees the booking')

    def test_sent_invoice_is_a_snapshot(self):
        res = self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)
        inv = self._july_invoice()
        inv.action_mark_sent()
        res.total_amount = 5000
        self.assertAlmostEqual(inv.gross, 1000)
        inv.write({'notes': 'Paid by transfer'})
        self.assertAlmostEqual(inv.gross, 1000)

    def test_status_flow(self):
        empty = self._july_invoice(owner=self.other_owner)
        with self.assertRaises(UserError):
            empty.action_mark_sent()
        self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)
        inv = self._july_invoice()
        inv.action_mark_sent()
        self.assertEqual(inv.state, 'sent')
        with self.assertRaises(UserError):
            inv.unlink()
        inv.action_mark_paid()
        self.assertEqual(inv.state, 'paid')
        with self.assertRaises(UserError):
            inv.action_cancel()
        empty.unlink()

    def test_choosing_a_frequency_starts_next_month(self):
        self.owner.sukoon_invoice_frequency = 'monthly'
        self.assertEqual(self.owner.sukoon_next_invoice_date, date(2026, 9, 1))
        self.owner.sukoon_invoice_frequency = False
        self.assertFalse(self.owner.sukoon_next_invoice_date)

    def test_cron_creates_scheduled_invoices(self):
        self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)
        self._res(date(2026, 5, 10), date(2026, 5, 12), 200)
        self._res(date(2026, 6, 5), date(2026, 6, 7), 100, prop=self.other_prop)
        self.owner.write({'sukoon_invoice_frequency': 'monthly',
                          'sukoon_next_invoice_date': date(2026, 6, 1)})
        self.other_owner.write({'sukoon_invoice_frequency': 'quarterly',
                                'sukoon_next_invoice_date': date(2026, 7, 1)})

        self.Invoice._cron_create_owner_invoices()

        mine = self.Invoice.search([('owner_id', '=', self.owner.id)], order='date_from')
        # Catches up: May (one booking), June (none, so skipped), July.
        self.assertEqual([(i.date_from, i.date_to) for i in mine],
                         [(date(2026, 5, 1), date(2026, 5, 31)),
                          (date(2026, 7, 1), date(2026, 7, 31))])
        self.assertEqual(self.owner.sukoon_next_invoice_date, date(2026, 9, 1))
        theirs = self.Invoice.search([('owner_id', '=', self.other_owner.id)])
        self.assertEqual((theirs.date_from, theirs.date_to),
                         (date(2026, 4, 1), date(2026, 6, 30)))
        self.assertEqual(self.other_owner.sukoon_next_invoice_date, date(2026, 10, 1))

        # Running again the same day creates nothing new.
        self.Invoice._cron_create_owner_invoices()
        self.assertEqual(self.Invoice.search_count(
            [('owner_id', 'in', (self.owner | self.other_owner).ids)]), 3)
        self.assertEqual(self.owner.sukoon_owner_invoice_count, 2)

    def test_report_renders(self):
        self._res(date(2026, 7, 2), date(2026, 7, 6), 1000)
        inv = self._july_invoice()
        html, _type = self.env['ir.actions.report']._render_qweb_html(
            'sukoon_pms.report_owner_invoice', inv.ids)
        html = html.decode()
        self.assertIn('Invoice Owner', html)
        self.assertIn(inv.name, html)
        self.assertIn('Amount due to owner', html)

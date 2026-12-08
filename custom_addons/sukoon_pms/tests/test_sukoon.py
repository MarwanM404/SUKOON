import base64
import io
from datetime import date

from freezegun import freeze_time
from PIL import Image

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSukoon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env['res.partner'].create({
            'name': 'Test Owner', 'is_property_owner': True})
        cls.other_owner = cls.env['res.partner'].create({
            'name': 'Other Owner', 'is_property_owner': True})
        cls.prop = cls.env['sukoon.property'].create({
            'name': 'Test Villa', 'owner_id': cls.owner.id,
            'nightly_rate': 200, 'commission_pct': 20})
        cls.other_prop = cls.env['sukoon.property'].create({
            'name': 'Other Flat', 'owner_id': cls.other_owner.id,
            'commission_pct': 10})

    def _res(self, start, end, prop=None, **vals):
        return self.env['sukoon.reservation'].create({
            'property_id': (prop or self.prop).id,
            'guest_name': 'Guest',
            'check_in': start,
            'check_out': end,
            **vals,
        })

    def test_amounts_and_reference(self):
        res = self._res(date(2026, 3, 1), date(2026, 3, 5), total_amount=1000)
        self.assertEqual(res.nights, 4)
        self.assertEqual(res.commission_pct, 20)
        self.assertAlmostEqual(res.commission_amount, 200)
        self.assertAlmostEqual(res.owner_payout, 800)
        self.assertEqual(res.owner_id, self.owner)
        self.assertTrue(res.name.startswith('RES/'))

    def test_commission_is_snapshotted(self):
        res = self._res(date(2026, 3, 1), date(2026, 3, 5), total_amount=1000)
        self.prop.commission_pct = 30
        self.assertEqual(res.commission_pct, 20,
                         'Changing the property rate must not rewrite past bookings')
        new = self._res(date(2026, 3, 5), date(2026, 3, 7), total_amount=100)
        self.assertEqual(new.commission_pct, 30)

    def test_checkout_must_follow_checkin(self):
        with self.assertRaises(ValidationError):
            self._res(date(2026, 3, 5), date(2026, 3, 5))

    def test_no_double_booking(self):
        self._res(date(2026, 4, 1), date(2026, 4, 5))
        with self.assertRaises(ValidationError):
            self._res(date(2026, 4, 4), date(2026, 4, 8))
        # Check-out day can be the next guest's check-in day.
        self._res(date(2026, 4, 5), date(2026, 4, 7))
        # Another property is unaffected.
        self._res(date(2026, 4, 2), date(2026, 4, 4), prop=self.other_prop)

    @freeze_time('2026-04-20')
    def test_cancelled_bookings_free_the_dates(self):
        first = self._res(date(2026, 5, 1), date(2026, 5, 5))
        first.action_cancel()
        self._res(date(2026, 5, 2), date(2026, 5, 4))
        # Reopening the cancelled one would now clash.
        with self.assertRaises(ValidationError):
            first.action_reopen()

    @freeze_time('2026-06-10')
    def test_state_follows_dates(self):
        past = self._res(date(2026, 6, 1), date(2026, 6, 3))
        now = self._res(date(2026, 6, 9), date(2026, 6, 12))
        arriving_today = self._res(date(2026, 6, 10), date(2026, 6, 11), prop=self.other_prop)
        future = self._res(date(2026, 6, 20), date(2026, 6, 22))
        leaving_today = self._res(date(2026, 6, 5), date(2026, 6, 9), prop=self.other_prop)
        self.assertEqual(past.state, 'completed')
        self.assertEqual(now.state, 'in_stay')
        self.assertEqual(arriving_today.state, 'in_stay', 'In stay from the check-in day')
        self.assertEqual(future.state, 'upcoming')
        self.assertEqual(leaving_today.state, 'completed')

        # Editing the dates updates the status straight away.
        arriving_today.write({'check_in': date(2026, 6, 11), 'check_out': date(2026, 6, 13)})
        self.assertEqual(arriving_today.state, 'upcoming')
        past.check_out = date(2026, 6, 4)
        self.assertEqual(past.state, 'completed')
        leaving_today.check_out = date(2026, 6, 10)
        self.assertEqual(leaving_today.state, 'completed')
        leaving_today.check_out = date(2026, 6, 11)
        self.assertEqual(leaving_today.state, 'in_stay', 'Extending a stay reopens it')

    def test_cron_moves_bookings_as_days_pass(self):
        with freeze_time('2026-06-01'):
            res = self._res(date(2026, 6, 3), date(2026, 6, 5))
            cancelled = self._res(date(2026, 6, 3), date(2026, 6, 5), prop=self.other_prop)
            cancelled.action_cancel()
            self.assertEqual(res.state, 'upcoming')
        Res = self.env['sukoon.reservation']
        with freeze_time('2026-06-03'):
            Res._cron_update_states()
            self.assertEqual(res.state, 'in_stay')
        with freeze_time('2026-06-05'):
            Res._cron_update_states()
            self.assertEqual(res.state, 'completed')
            self.assertEqual(cancelled.state, 'cancelled', 'Cancelled bookings never move')

    @freeze_time('2026-06-10')
    def test_default_order_by_status(self):
        cancelled = self._res(date(2026, 6, 20), date(2026, 6, 22), prop=self.other_prop)
        cancelled.action_cancel()
        completed = self._res(date(2026, 6, 1), date(2026, 6, 3))
        upcoming = self._res(date(2026, 6, 20), date(2026, 6, 22))
        in_stay = self._res(date(2026, 6, 9), date(2026, 6, 12))
        found = self.env['sukoon.reservation'].search(
            [('id', 'in', (cancelled | completed | upcoming | in_stay).ids)])
        self.assertEqual(found.mapped('state'),
                         ['upcoming', 'in_stay', 'completed', 'cancelled'])

    def test_cancel_and_reopen(self):
        with freeze_time('2026-06-10'):
            res = self._res(date(2026, 6, 9), date(2026, 6, 12))
            res.action_cancel()
            self.assertEqual(res.state, 'cancelled')
            res.action_reopen()
            self.assertEqual(res.state, 'in_stay', 'Reopening goes back to what the dates say')
            done = self._res(date(2026, 6, 1), date(2026, 6, 3))
            with self.assertRaises(UserError):
                done.action_cancel()
            with self.assertRaises(UserError):
                res.action_reopen()

    def test_owner_statement(self):
        self._res(date(2026, 7, 2), date(2026, 7, 6), total_amount=1000)       # counts
        self._res(date(2026, 7, 10), date(2026, 7, 12), total_amount=500,
                  state='cancelled')                                          # cancelled
        self._res(date(2026, 8, 1), date(2026, 8, 3), total_amount=400)       # next month
        self._res(date(2026, 7, 3), date(2026, 7, 5), prop=self.other_prop,
                  total_amount=999)                                           # other owner
        self.env['sukoon.expense'].create({
            'name': 'Plumber', 'property_id': self.prop.id,
            'amount': 150, 'date': date(2026, 7, 15)})
        self.env['sukoon.expense'].create({
            'name': 'June bill', 'property_id': self.prop.id,
            'amount': 70, 'date': date(2026, 6, 30)})
        st = self.env['sukoon.owner.statement'].create({
            'owner_id': self.owner.id,
            'date_from': date(2026, 7, 1), 'date_to': date(2026, 7, 31)})
        self.assertEqual(st.booking_count, 1)
        self.assertEqual(st.expense_count, 1)
        self.assertAlmostEqual(st.gross, 1000)
        self.assertAlmostEqual(st.commission, 200)
        self.assertAlmostEqual(st.expense_total, 150)
        self.assertAlmostEqual(st.net_payout, 650)

    def test_dashboard_data(self):
        data = self.env['sukoon.reservation'].get_dashboard_data()
        for key in ('kpis', 'statement', 'arrivals', 'departures', 'open_tasks', 'domains'):
            self.assertIn(key, data)
        self.assertGreaterEqual(data['kpis']['active_properties'], 2)

    def test_home_action_for_sukoon_users(self):
        dashboard = self.env.ref('sukoon_pms.action_sukoon_dashboard')
        sukoon_group = self.env.ref('sukoon_pms.group_sukoon_user')
        internal = self.env.ref('base.group_user')
        Users = self.env['res.users'].with_context(no_reset_password=True)

        staff = Users.create({'name': 'Staff', 'login': 'sukoon_staff',
                              'group_ids': [(6, 0, [sukoon_group.id])]})
        self.assertEqual(staff.action_id.id, dashboard.id)

        other = Users.create({'name': 'Other', 'login': 'sukoon_other',
                              'group_ids': [(6, 0, [internal.id])]})
        self.assertFalse(other.action_id, 'Non-Sukoon users keep the default landing page')
        other.write({'group_ids': [(4, sukoon_group.id)]})
        self.assertEqual(other.action_id.id, dashboard.id, 'Joining Sukoon sets the dashboard')

        chosen = self.env.ref('sukoon_pms.action_sukoon_reservation')
        picky = Users.create({'name': 'Picky', 'login': 'sukoon_picky',
                              'action_id': chosen.id,
                              'group_ids': [(6, 0, [sukoon_group.id])]})
        self.assertEqual(picky.action_id.id, chosen.id, 'A chosen home action is never overwritten')

        self.assertEqual(self.env.ref("base.user_admin").action_id.id, dashboard.id)

    def test_property_photo(self):
        buf = io.BytesIO()
        Image.new('RGB', (1600, 900), (180, 145, 79)).save(buf, format='JPEG')
        self.prop.image_1920 = base64.b64encode(buf.getvalue())
        self.assertTrue(self.prop.image_512, 'Card-size copy is generated')
        self.assertTrue(self.prop.image_128)
        self.prop.image_1920 = False
        self.assertFalse(self.prop.image_512)

    def test_counts_on_property_and_owner(self):
        self._res(date(2026, 9, 1), date(2026, 9, 3))
        self.env['sukoon.task'].create({
            'name': 'Clean', 'property_id': self.prop.id, 'due_date': date(2026, 9, 3)})
        self.env['sukoon.task'].create({
            'name': 'Done job', 'property_id': self.prop.id,
            'due_date': date(2026, 9, 1), 'state': 'done'})
        self.assertEqual(self.prop.reservation_count, 1)
        self.assertEqual(self.prop.open_task_count, 1)
        self.assertEqual(self.owner.sukoon_property_count, 1)

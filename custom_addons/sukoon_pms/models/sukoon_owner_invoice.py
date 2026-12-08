from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

FREQUENCY_MONTHS = {'monthly': 1, 'quarterly': 3}


def invoice_period(invoice_date, frequency):
    """The period an invoice issued on `invoice_date` covers.

    It is the full month(s) before the invoice date's month, e.g. a monthly
    invoice on 5 Dec covers 1-30 Nov; a quarterly one on 1 Jan covers Oct-Dec.
    """
    period_end = invoice_date.replace(day=1) - relativedelta(days=1)
    period_start = invoice_date.replace(day=1) - relativedelta(
        months=FREQUENCY_MONTHS[frequency])
    return period_start, period_end


class SukoonOwnerInvoice(models.Model):
    """What we owe an owner for a period: bookings minus our commission.

    Expenses are deliberately left out (they stay on the Owner Statement).
    Booking figures are copied onto lines when the invoice is built, so a
    sent invoice never changes if a booking is edited later.
    """
    _name = 'sukoon.owner.invoice'
    _description = 'Owner Invoice'
    _inherit = ['mail.thread']
    _order = 'invoice_date desc, id desc'

    name = fields.Char(
        string='Reference', required=True, copy=False, readonly=True,
        default=lambda self: self.env._('New'))
    owner_id = fields.Many2one(
        'res.partner', string='Owner', required=True, index=True, tracking=True,
        domain=[('is_property_owner', '=', True)])
    invoice_date = fields.Date(
        string='Invoice Date', required=True, tracking=True,
        default=fields.Date.context_today)
    date_from = fields.Date(string='Period From', required=True)
    date_to = fields.Date(string='Period To', required=True)
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    line_ids = fields.One2many(
        'sukoon.owner.invoice.line', 'invoice_id', string='Bookings', copy=False)
    booking_count = fields.Integer(compute='_compute_totals', store=True)
    gross = fields.Monetary(string='Bookings Total', compute='_compute_totals', store=True)
    commission = fields.Monetary(
        string='Management Commission', compute='_compute_totals', store=True)
    net_payout = fields.Monetary(
        string='Amount Due to Owner', compute='_compute_totals', store=True)
    state = fields.Selection(
        [('draft', 'Draft'),
         ('sent', 'Sent'),
         ('paid', 'Paid'),
         ('cancelled', 'Cancelled')],
        string='Status', default='draft', required=True, tracking=True, copy=False)
    notes = fields.Text()

    @api.depends('line_ids.total_amount', 'line_ids.commission_amount')
    def _compute_totals(self):
        for inv in self:
            inv.booking_count = len(inv.line_ids)
            inv.gross = sum(inv.line_ids.mapped('total_amount'))
            inv.commission = sum(inv.line_ids.mapped('commission_amount'))
            inv.net_payout = inv.gross - inv.commission

    @api.constrains('date_from', 'date_to')
    def _check_period(self):
        for inv in self:
            if inv.date_from and inv.date_to and inv.date_to < inv.date_from:
                raise ValidationError(self.env._('The period must end after it starts.'))

    # ------------------------------------------------------------------
    # Building the booking lines
    # ------------------------------------------------------------------

    def _find_bookings(self):
        """Bookings of this owner checking in during the period that are not
        cancelled and not already on another (non-cancelled) invoice."""
        self.ensure_one()
        taken = self.env['sukoon.owner.invoice.line'].search([
            ('invoice_id', '!=', self.id),
            ('invoice_id.state', '!=', 'cancelled'),
            ('reservation_id', '!=', False),
        ]).reservation_id
        return self.env['sukoon.reservation'].search([
            ('owner_id', '=', self.owner_id.id),
            ('state', '!=', 'cancelled'),
            ('check_in', '>=', self.date_from),
            ('check_in', '<=', self.date_to),
            ('id', 'not in', taken.ids),
        ], order='check_in asc, id asc')

    def _fill_lines(self):
        for inv in self:
            commands = [fields.Command.clear()] + [
                fields.Command.create({
                    'reservation_id': res.id,
                    'property_id': res.property_id.id,
                    'guest_name': res.guest_name,
                    'check_in': res.check_in,
                    'check_out': res.check_out,
                    'nights': res.nights,
                    'total_amount': res.total_amount,
                    'commission_pct': res.commission_pct,
                    'commission_amount': res.commission_amount,
                }) for res in inv._find_bookings()]
            inv.line_ids = commands

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', self.env._('New')) == self.env._('New'):
                vals['name'] = (self.env['ir.sequence'].next_by_code('sukoon.owner.invoice')
                                or self.env._('New'))
        invoices = super().create(vals_list)
        invoices.filtered(lambda i: not i.line_ids)._fill_lines()
        return invoices

    def write(self, vals):
        res = super().write(vals)
        if {'owner_id', 'date_from', 'date_to'} & set(vals):
            self.filtered(lambda i: i.state == 'draft')._fill_lines()
        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft_or_cancelled(self):
        if any(inv.state in ('sent', 'paid') for inv in self):
            raise UserError(self.env._(
                'Sent or paid invoices cannot be deleted. Cancel them instead.'))

    # ------------------------------------------------------------------
    # Status buttons
    # ------------------------------------------------------------------

    def _check_state_in(self, allowed):
        labels = dict(self._fields['state'].selection)
        for inv in self:
            if inv.state not in allowed:
                raise UserError(self.env._(
                    '%(ref)s is %(state)s and cannot be changed that way.',
                    ref=inv.name, state=labels[inv.state]))

    def action_refresh_lines(self):
        self._check_state_in(['draft'])
        self._fill_lines()

    def action_mark_sent(self):
        self._check_state_in(['draft'])
        if any(not inv.line_ids for inv in self):
            raise UserError(self.env._('An invoice without bookings cannot be sent.'))
        self.write({'state': 'sent'})

    def action_mark_paid(self):
        self._check_state_in(['draft', 'sent'])
        self.write({'state': 'paid'})

    def action_cancel(self):
        self._check_state_in(['draft', 'sent'])
        self.write({'state': 'cancelled'})

    def action_reset_draft(self):
        """Back to draft, rebuilding the lines from the current bookings."""
        self._check_state_in(['sent', 'cancelled'])
        self.write({'state': 'draft'})
        self._fill_lines()

    # ------------------------------------------------------------------
    # Scheduled invoices
    # ------------------------------------------------------------------

    @api.model
    def _create_scheduled_invoice(self, owner, invoice_date):
        """One owner's invoice for the period before `invoice_date`.

        Returns the invoice, or nothing when that period is already invoiced
        or has no bookings to pay out.
        """
        date_from, date_to = invoice_period(invoice_date, owner.sukoon_invoice_frequency)
        already = self.search_count([
            ('owner_id', '=', owner.id),
            ('state', '!=', 'cancelled'),
            ('date_from', '=', date_from),
            ('date_to', '=', date_to),
        ])
        if already:
            return self.browse()
        invoice = self.create({
            'owner_id': owner.id,
            'invoice_date': invoice_date,
            'date_from': date_from,
            'date_to': date_to,
        })
        if not invoice.line_ids:
            invoice.unlink()
            return self.browse()
        return invoice

    @api.model
    def _cron_create_owner_invoices(self):
        """Daily: create the invoices of every owner whose invoice date came."""
        today = fields.Date.context_today(self)
        owners = self.env['res.partner'].search([
            ('is_property_owner', '=', True),
            ('sukoon_invoice_frequency', '!=', False),
            ('sukoon_next_invoice_date', '<=', today),
        ])
        for owner in owners:
            # Catch up if the server was off on one or more invoice dates.
            for _guard in range(36):
                due = owner.sukoon_next_invoice_date
                if not due or due > today:
                    break
                self._create_scheduled_invoice(owner, due)
                owner.sukoon_next_invoice_date = due + relativedelta(
                    months=FREQUENCY_MONTHS[owner.sukoon_invoice_frequency])


class SukoonOwnerInvoiceLine(models.Model):
    """One booking on an owner invoice, with its figures copied in."""
    _name = 'sukoon.owner.invoice.line'
    _description = 'Owner Invoice Line'
    _order = 'check_in, id'

    invoice_id = fields.Many2one(
        'sukoon.owner.invoice', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(related='invoice_id.currency_id')
    reservation_id = fields.Many2one(
        'sukoon.reservation', string='Reservation', ondelete='set null', index=True)
    property_id = fields.Many2one('sukoon.property', string='Property')
    guest_name = fields.Char(string='Guest')
    check_in = fields.Date(string='Check-in')
    check_out = fields.Date(string='Check-out')
    nights = fields.Integer()
    total_amount = fields.Monetary(string='Booking Value')
    commission_pct = fields.Float(string='Commission (%)')
    commission_amount = fields.Monetary(string='Commission')
    owner_payout = fields.Monetary(
        string='Owner Payout', compute='_compute_owner_payout', store=True)

    @api.depends('total_amount', 'commission_amount')
    def _compute_owner_payout(self):
        for line in self:
            line.owner_payout = line.total_amount - line.commission_amount

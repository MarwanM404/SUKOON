from dateutil.relativedelta import relativedelta

from odoo import api, fields, models


class ResPartner(models.Model):
    """Owners are ordinary contacts flagged as property owners."""
    _inherit = 'res.partner'

    is_property_owner = fields.Boolean(string='Property Owner')
    payout_notes = fields.Text(
        string='Payout Notes',
        help='How and when this owner is paid, e.g. bank transfer monthly on the 5th.',
    )
    sukoon_property_ids = fields.One2many(
        'sukoon.property', 'owner_id', string='Owned Properties')
    sukoon_property_count = fields.Integer(
        string='Rental Properties', compute='_compute_sukoon_property_count')

    # Automatic owner invoices (bookings minus commission, no expenses).
    sukoon_invoice_frequency = fields.Selection(
        [('monthly', 'Monthly'), ('quarterly', 'Quarterly')],
        string='Invoice Frequency',
        help="Leave empty to create this owner's invoices by hand only.")
    sukoon_next_invoice_date = fields.Date(
        string='Next Invoice Date', compute='_compute_sukoon_next_invoice_date',
        store=True, readonly=False,
        help="On this day an invoice is created for the full month(s) before "
             "it, then the date moves on by one month or one quarter.")
    sukoon_owner_invoice_ids = fields.One2many(
        'sukoon.owner.invoice', 'owner_id', string='Owner Invoices')
    sukoon_owner_invoice_count = fields.Integer(
        string='Owner Invoice Count', compute='_compute_sukoon_owner_invoice_count')

    @api.depends('sukoon_property_ids')
    def _compute_sukoon_property_count(self):
        for partner in self:
            partner.sukoon_property_count = len(partner.sukoon_property_ids)

    @api.depends('sukoon_invoice_frequency')
    def _compute_sukoon_next_invoice_date(self):
        # Choosing a frequency starts the schedule on the 1st of next month.
        first_of_next_month = (fields.Date.context_today(self).replace(day=1)
                               + relativedelta(months=1))
        for partner in self:
            if not partner.sukoon_invoice_frequency:
                partner.sukoon_next_invoice_date = False
            elif not partner.sukoon_next_invoice_date:
                partner.sukoon_next_invoice_date = first_of_next_month
            else:
                partner.sukoon_next_invoice_date = partner.sukoon_next_invoice_date

    @api.depends('sukoon_owner_invoice_ids')
    def _compute_sukoon_owner_invoice_count(self):
        for partner in self:
            partner.sukoon_owner_invoice_count = len(partner.sukoon_owner_invoice_ids)

    def action_view_sukoon_owner_invoices(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'sukoon_pms.action_sukoon_owner_invoice')
        action['domain'] = [('owner_id', '=', self.id)]
        action['context'] = {'default_owner_id': self.id}
        return action

    def action_view_sukoon_properties(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'sukoon_pms.action_sukoon_property')
        action['domain'] = [('owner_id', '=', self.id)]
        action['context'] = {'default_owner_id': self.id}
        return action

    def action_open_owner_statement(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'sukoon_pms.action_sukoon_owner_statement')
        action['context'] = {'default_owner_id': self.id}
        return action

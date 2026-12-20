import asyncio
import csv
import io
import unittest

from branding import ExportBranding, spreadsheet_cell


class ExportBrandingTests(unittest.TestCase):
    def test_labels_preserve_columns_values_and_machine_identifiers(self):
        async def simulate(training):
            messages = []
            async def endpoint(scope, receive, send):
                await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'text/csv')]})
                await send({'type':'http.response.body','body':b'Branch,Operator,Barcode,Amount\r\nPWD (Demo),Demo Cashier,DEMO-0001,10.50\r\n'})
            async def capture(message):
                messages.append(message)
            await ExportBranding(endpoint)({'type':'http','state':{'training_environment':training}},None,capture)
            return dict(messages[0]['headers']),list(csv.reader(io.StringIO(messages[1]['body'].decode('utf-8-sig'))))

        headers,rows=asyncio.run(simulate(True))
        self.assertEqual(headers[b'x-cheema-training'],b'1')
        self.assertEqual(rows,[['Branch','Operator','Barcode','Amount'],['PWD','Muhammad Usman','DEMO-0001','10.50']])
        original,_=asyncio.run(simulate(False))
        self.assertNotIn(b'x-cheema-training',original)


    def test_spreadsheet_text_is_neutralized_and_signed_money_stays_numeric(self):
        for value in ("=text", " +text", "-text", "@text", "\ttext"):
            with self.subTest(value=value):
                self.assertEqual(spreadsheet_cell(value), "'" + value)
        for value in ("-10.50", "0", "000123", "Product"):
            with self.subTest(value=value):
                self.assertEqual(spreadsheet_cell(value), value)

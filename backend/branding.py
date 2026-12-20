"""Presentation labels for exports without changing stored identities."""
import csv
import io
import re

NAME = 'Cheema Atta Chakki & Store'
ALIASES = {'Demo Owner':'Dildar Cheema','Dildar Ahmed':'Dildar Cheema','Demo Branch Manager':'Muhammad Usman','Demo Cashier':'Muhammad Usman','Ali Raza':'Muhammad Usman',
           'Demo Chakki Worker':'Muhammad Bilal','Demo Cash Register':'Main Cash Register',
           'Demo JazzCash':'JazzCash Collections','Demo EasyPaisa':'EasyPaisa Collections','Demo Bank Account':'Business Bank Account',
           'DEMO_ACCOUNT_SETUP':'ACCOUNT_SETUP'}


def label(value, training=False):
    if training and value in ALIASES:
        return ALIASES[value]
    if training:
        value = re.sub(r'(?<=· )03[0-9]{9}$','JazzCash Counter Wallet',value)
        for old,new in ALIASES.items():
            if ' · ' in value and value.endswith(' · '+old):
                return value.removesuffix(old)+new
    if not training:
        return value
    value = re.sub(r'\s*\(demo\)\s*$', '', value, flags=re.I)
    return re.sub(r'(?<![\w.-])(?:demo|training (?:environment|data))(?![\w.-])', 'sample', value, flags=re.I)


def spreadsheet_cell(value):
    candidate = value.lstrip()
    if value.startswith(("\t", "\r", "\n")) or (
        candidate.startswith(("=", "+", "-", "@"))
        and not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value)
    ):
        return "'" + value
    return value


class ExportBranding:
    def __init__(self, app, training=False):
        self.app = app
        self.training = training

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        start = None
        body = bytearray()

        async def present(message):
            nonlocal start
            if message['type'] == 'http.response.start':
                if self.training or scope.get('state', {}).get('training_environment'):
                    message = {**message,'headers':[*message['headers'],(b'x-cheema-training',b'1')]}
                if any(k == b'content-type' and v.startswith(b'text/csv') for k,v in message['headers']):
                    start = message
                    return
            if message['type'] != 'http.response.body' or start is None:
                await send(message)
                return
            body.extend(message.get('body', b''))
            if message.get('more_body', False):
                return
            output = io.StringIO(newline='')
            writer = csv.writer(output)
            training = self.training or scope.get('state', {}).get('training_environment')
            for row in csv.reader(io.StringIO(body.decode('utf-8-sig'), newline='')):
                writer.writerow([spreadsheet_cell(label(value, training)) for value in row])
            result = output.getvalue().encode('utf-8-sig')
            headers = [(k,v) for k,v in start['headers'] if k != b'content-length']
            await send({**start, 'headers':headers+[(b'content-length',str(len(result)).encode())]})
            await send({'type':'http.response.body','body':result})

        await self.app(scope, receive, present)

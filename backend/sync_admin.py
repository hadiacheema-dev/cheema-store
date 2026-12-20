"""Central owner console. Authenticate using a runtime secret or a hidden prompt."""
import argparse
from getpass import getpass
import json
from os import environ
from pathlib import Path

from sync_worker import SyncError, Transport


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('enroll','approve','report','devices','rotate','revoke','recover','conflicts','resolve','catalogue'))
    parser.add_argument('arguments',nargs='*')
    args=parser.parse_args()
    action=args.action
    expected={'enroll':1,'approve':2,'report':0,'devices':0,'rotate':1,'revoke':1,'recover':1,'conflicts':0,'resolve':2,'catalogue':1}
    if len(args.arguments)!=expected[action]:
        parser.error('Expected arguments: enroll IDENTITY_FILE; approve BRANCH DIGEST; rotate/revoke/recover DEVICE_ID; resolve ID RESULT; catalogue UPDATE_FILE')
    token=environ.get('UTILITY_SYNC_ADMIN_TOKEN') or getpass('Central owner credential: ')
    try:
        transport=Transport(environ['UTILITY_SYNC_URL'],token,'')
        values=args.arguments
        if action in ('enroll','catalogue'):
            result=transport.request('/admin/devices' if action=='enroll' else '/admin/catalogue',json.loads(Path(values[0]).read_text(encoding='utf-8-sig')))
        elif action=='approve':
            result=transport.request(f'/admin/bootstrap/{values[0]}/{values[1]}',method='POST')
        elif action in ('rotate','revoke','recover'):
            result=transport.request(f'/admin/devices/{values[0]}/{action}',method='POST')
        elif action=='resolve':
            result=transport.request(f'/admin/conflicts/{int(values[0])}',{'result':values[1],'note':input('Reason and correction reference: ')})
        else:
            result=transport.request('/admin/'+action)
        if isinstance(result,dict) and 'credential' in result:
            print('One-time device credential. Store it with the branch service credentials.')
        print(json.dumps(result,indent=2,ensure_ascii=False))
    except (SyncError,KeyError,ValueError,OSError) as error:
        parser.exit(1,f'Central command failed ({error.code if isinstance(error,SyncError) else type(error).__name__}).\n')


if __name__=='__main__':
    main()

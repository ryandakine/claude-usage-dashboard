#!/usr/bin/env python3
"""Print a taskbar readout, falling back to the local meter when offline."""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from urllib.request import Request

try:
    from . import usage_core as core
    from .collector import load_config, read_meter, urlopen, validate_url
except ImportError:
    import usage_core as core
    from collector import load_config, read_meter, urlopen, validate_url


def local_weekly(config, now):
    meter = read_meter(config.get('meter_file', Path.home()/'.claude/.state/plan-usage.json'))
    thresholds = config.get('thresholds', [70,90,93])
    expired = bool(meter and now >= meter['resets_at'])
    pct = meter['pct_7d'] if meter and not expired else None
    z = core.zone(pct,thresholds)
    age = max(0,now-meter['ts']) if meter else None
    p = core.empty_projection()
    if meter and not expired:
        p = core.projection(pct,meter['ts'],meter['resets_at'],now,thresholds)
    return dict(pct=pct,zone=z,zone_label=core.ZONE_LABELS[z],age_s=age,
        stale=bool(age is not None and age > config.get('stale_minutes',30)*60),expired=expired,
        source_host='local meter',projection=p,resets_at=meter['resets_at'] if meter else None)


def when(ts):
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().strftime('%a %-I:%M %p')
    except (OverflowError, OSError, ValueError, TypeError):
        return '?'


def account_rows(accounts):
    rows = []
    for a in accounts if isinstance(accounts, list) else []:
        try:
            label = str(a['label'])[:40]
            if a.get('kind') == 'balance':
                b = a.get('balance') or {}
                amount = b.get('amount')
                if type(amount) in (int, float) and math.isfinite(amount):
                    cur = str(b.get('currency'))[:3]
                    value = f'${amount:.2f}' if cur == 'USD' else f'{amount:.2f} {cur}'
                else:
                    value = '?'
                status = a.get('status')
                used = b.get('used_pct')
                used = used if type(used) in (int, float) and math.isfinite(used) and 0 <= used <= 100 else None
                note = 'prepaid balance' + ('' if used is None else f', {used:.0f}% of last top-up used')
                if a.get('error'):
                    note += ' (last read failed)'
                if a.get('stale'):
                    note += ' (old reading)'
                rows.append(dict(label=label, pct=used, value=value, note=note,
                                 level=status if status in ('ok', 'high', 'out') else 'none'))
                continue
            if a.get('kind') != 'meter':
                act = a.get('activity') or {}
                rows.append(dict(label=label, pct=None, level='none',
                                 value=str(a.get('status_label') or '')[:20],
                                 note=f"{int(act.get('calls', 0))} calls today"))
                continue
            limits = a.get('limits') or []
            wk = next((x for x in limits if x.get('window_minutes') == 10080), None)
            out = a.get('status') == 'out'
            pct = float(wk['used_pct']) if wk and wk.get('used_pct') is not None else None
            if pct is not None and not (math.isfinite(pct) and 0 <= pct <= 100):
                pct = None
            if out and a.get('until'):
                note = 'out until ' + when(a['until'])
            elif wk and wk.get('resets_at'):
                note = 'week resets ' + when(wk['resets_at'])
            else:
                note = str(a.get('status_label') or '')[:30]
            if a.get('stale'):
                note += ' (old reading)'
            level = 'out' if out else ('high' if a.get('status') == 'high' else 'ok')
            value = 'OUT' if out else ('?' if pct is None else f'{pct:.0f}%')
            rows.append(dict(label=label, pct=100.0 if out else pct, level=level, value=value, note=note))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return rows


def card(w, accounts, offline, thresholds):
    stop = thresholds[-1]
    pct = w['pct']; p = w['projection']
    if w['expired']:
        pace = 'Reset passed, waiting for a new reading'
    elif pct is None:
        pace = 'No reading yet'
    elif p.get('stop_now'):
        pace = f'Past the {stop}% stop line'
    elif not p.get('available') or p.get('landing_pct') is None:
        pace = 'No pace yet'
    elif p['landing_pct'] >= stop and p.get('stop_at'):
        pace = f"Over pace: hits {stop}% {when(p['stop_at'])}"
    else:
        pace = f"On pace: lands {p['landing_pct']:.0f}% at reset"
    detail = []
    if p.get('available') and p.get('pace_per_hour') is not None:
        detail.append(f"+{p['pace_per_hour']:.2f}%/h, lands {p['landing_pct']:.0f}%")
    if w.get('resets_at'):
        detail.append('resets ' + when(w['resets_at']))
    if w['age_s'] is not None and (w['stale'] or offline):
        detail.append(f"reading {int(w['age_s']//60)} min old")
    if offline:
        detail.append('server unreachable')
    return dict(pct=pct, zone=w['zone'], zone_label=w['zone_label'], stop=stop, pace=pace,
                detail=' · '.join(detail), accounts=account_rows(accounts))


def readout(config, format='text', now=None):
    now = time.time() if now is None else now
    url = validate_url(config['server_url'])
    offline = False
    accounts = []
    try:
        with urlopen(Request(url+'/api/summary'),timeout=3) as response:
            data = response.read(1024*1024+1)
        if len(data)>1024*1024:
            raise ValueError('summary too large')
        summary = json.loads(data)
        w = summary['weekly']
        # Treat malformed responses as unavailable, preserving local fallback.
        if w['zone'] not in core.ZONE_LABELS or type(w['stale']) is not bool or type(w['expired']) is not bool:
            raise ValueError('invalid summary')
        if w['pct'] is not None and (type(w['pct']) not in (int,float) or not 0 <= w['pct'] <= 100):
            raise ValueError('invalid percentage')
        for key in ('projection','age_s','source_host','zone_label'):
            if key not in w:
                raise ValueError('incomplete summary')
        if not isinstance(w['projection'],dict) or 'available' not in w['projection']:
            raise ValueError('invalid projection')
        accounts = summary.get('accounts') or []
    except (OSError, ValueError, KeyError, TypeError):
        offline = True
        w = local_weekly(config,now)
    pct = w['pct']; p = w['projection']
    if w['expired']:
        text = 'WK reset'
    elif pct is None:
        text = 'WK --'
    else:
        text = f'WK {pct:.0f}%'
        if p['available'] and p.get('landing_pct') is not None:
            text += f" ▸{p['landing_pct']:.0f}%"
    text += '?' if w['stale'] else ''
    text += '*' if offline else ''
    details = [w['zone_label']]
    if w['expired']:
        details.append('reset passed, waiting for a new reading')
    elif pct is None:
        details.append('no plan reading yet')
    if w['age_s'] is not None:
        details.append(f"as of {int(w['age_s']//60)} min ago from {w['source_host']}")
    if w['stale']:
        details.append('stale reading')
    if offline:
        details.append('server unreachable; local fallback')
    if p.get('available'):
        details.append(f"projected {p['landing_pct']:.0f}% at reset; {p['pace_per_hour']:.2f}% per hour")
        if p['stop_now']:
            details.append('hard stop now')
        elif p['stop_maybe_passed']:
            details.append('hard-stop time may already have passed at this pace')
        elif p['stop_at'] is not None:
            details.append('hard stop at '+datetime.fromtimestamp(p['stop_at']).astimezone().strftime('%a %H:%M %Z'))
        else:
            details.append("won't reach the hard-stop line before reset")
    tooltip = '\n'.join(details)
    if format == 'cinnamon':
        return dict(text=text,tooltip=tooltip,zone=w['zone'],stale=w['stale'],offline=offline,expired=w['expired'],url=url,
                    card=card(w,accounts,offline,config.get('thresholds',[70,90,93])))
    if format == 'waybar':
        classes = ['zone-'+w['zone']]
        if w['stale']:
            classes.append('stale')
        if offline:
            classes.append('offline')
        if w['expired']:
            classes.append('expired')
        return {'text':text,'tooltip':tooltip,'class':classes,'percentage':pct}
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--format',choices=('cinnamon','waybar','text'),default='text')
    parser.add_argument('--config',type=Path,default=Path.home()/'.config/usage-dashboard/collector.json')
    args = parser.parse_args(argv)
    try:
        result = readout(load_config(args.config),args.format)
    except (OSError,ValueError,KeyError,TypeError):
        # A missing config must still yield a usable taskbar placeholder.
        if args.format == 'text':
            result = 'WK --*'
        elif args.format == 'waybar':
            result = dict(text='WK --*',tooltip='collector config unavailable',
                          **{'class':['zone-unknown','offline'],'percentage':None})
        else:
            result = dict(text='WK --*',tooltip='collector config unavailable',zone='unknown',
                          stale=False,offline=True,expired=False,url='')
    print(result if isinstance(result,str) else json.dumps(result,allow_nan=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())

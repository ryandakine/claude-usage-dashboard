#!/usr/bin/env python3
"""Print a taskbar readout, falling back to the local meter when offline."""
import argparse
from datetime import datetime
import json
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


def readout(config, format='text', now=None):
    now = time.time() if now is None else now
    url = validate_url(config['server_url'])
    offline = False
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
        return dict(text=text,tooltip=tooltip,zone=w['zone'],stale=w['stale'],offline=offline,expired=w['expired'],url=url)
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

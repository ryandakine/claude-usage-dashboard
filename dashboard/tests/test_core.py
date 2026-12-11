import json
import pytest
from dashboard import usage_core as c


def line(**changes):
    d = {'type': 'assistant', 'sessionId': 'session-a', 'timestamp': '2026-12-10T00:00:00Z',
         'cwd': '/projects/example', 'message': {'id': 'msg-a', 'model': 'claude-opus-5-5',
         'usage': {'input_tokens': 100, 'output_tokens': 200, 'cache_creation_input_tokens': 1000}}}
    d.update(changes)
    return d


def parse(d):
    return c.parse_line(json.dumps(d).encode(), False)


def test_t6_prices():
    assert c.price_for('claude-opus-5-5-20261201', 0, 'standard').input == 4
    assert c.price_for('claude-opus-5', 0, 'standard').input == 5
    assert c.price_for('claude-haiku-5-5', 100000, 'standard').input == .1
    assert c.price_for('claude-haiku-5-5', 100001, 'standard').output == 2.5
    assert c.price_for('future-opus', 0, 'fast').price_guessed
    assert c.price_for('future-opus', 0, 'fast').input == 8
    assert c.price_for('alien', 0, 'standard').input == 0
    d = line(); d['message']['usage'].update(cache_creation={'ephemeral_1h_input_tokens': 400})
    m = parse(d)
    assert c.cost(m) == pytest.approx((100*4 + 200*20 + 600*5 + 400*8)/1e6)
    m['speed'] = 'fast'
    assert c.cost(m) == pytest.approx(2*(100*4 + 200*20 + 600*5 + 400*8)/1e6)


@pytest.mark.parametrize('pct,expected,label', [(69.9,'ok','OK'),(70,'cheaper','SWITCH TO CHEAPER MODELS'),
    (89.9,'cheaper','SWITCH TO CHEAPER MODELS'),(90,'no-helpers','NO NEW HELPERS'),
    (92.9,'no-helpers','NO NEW HELPERS'),(93,'stop','HARD STOP'),(100,'stop','HARD STOP'),(None,'unknown','NO READING')])
def test_t7_zones(pct,expected,label):
    assert c.zone(pct) == expected
    assert c.ZONE_LABELS[expected] == label


def test_t8_t17_projection():
    end = 2000000; start = end - 604800
    assert c.projection(10,start+23*3600,end,start+25*3600)['available_at'] == start+86400
    p = c.projection(40,start+48*3600,end,start+72*3600)
    assert p['pace_per_hour'] == pytest.approx(40/48)
    assert p['landing_pct'] == 140
    assert p['stop_at'] == pytest.approx(start+93/(40/48)*3600)
    assert c.projection(40,start+48*3600,end,end-1)['stop_maybe_passed']
    assert c.projection(93,start+48*3600,end,start+48*3600)['stop_now']
    assert c.projection(0,start+48*3600,end,start+48*3600)['stop_at'] is None
    assert c.projection(5,start+48*3600,end,start+48*3600)['stop_at'] is None
    assert c.projection(50,start+48*3600,end,end) == {'expired': True}


def test_t19_window():
    assert c.same_window(10000,10002)
    assert c.same_window(10000,13600)
    assert not c.same_window(10000,10000+604800)


def test_t21_parse_edges():
    d=line(); del d['message']['id']; d['requestId']='request-a'; d['uuid']='uuid-a'
    assert parse(d)['key']=='request-a'
    del d['requestId']; assert parse(d)['key']=='uuid-a'
    del d['uuid']; assert isinstance(parse(d),c.Skip)
    d=line(); d['message']['model']='<synthetic>'; assert parse(d) is None
    assert c.parse_line(b'not json\xff',False) is None
    d=line(); d['message']['usage']['cache_creation']={}
    assert parse(d)['cw_5m']==1000
    d['isSidechain']=True; assert parse(d)['is_helper']
    assert c.parse_line(json.dumps(line()).encode(), True)['is_helper']
    assert c.sanitize_model('ABC !')=='abc__'
    assert c.sanitize_model('')=='unknown'
    assert c.sanitize_project('/parent/proj\nname', '/elsewhere')=='projname'
    assert c.sanitize_project('/example', '/example')=='~'
    assert c.sanitize_project('', '/example')=='/'
    for raw in (b'[]', b'null', b'{"type":"assistant","message":null}', b'{}'):
        assert c.parse_line(raw,False) is None


def test_t21_invalid_utf8_inside_valid_assistant_line():
    raw=json.dumps(line()).encode().replace(b'example',b'bad\xffproject')
    parsed=c.parse_line(raw,False)
    assert parsed['out']==200
    assert parsed['project']=='bad\ufffdproject'

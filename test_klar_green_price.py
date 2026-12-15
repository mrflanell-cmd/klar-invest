from fastapi.testclient import TestClient
from app import app
from klar_green_price import buy_and_exit

def test_noba_examples():
    bars = [('2026-12-03',101.4,102,98.2,99.4),('2026-12-04',99.0,102,98.0,101.2),
            ('2026-12-07',102,104,101,104),('2026-12-08',104,107.2,104,104.6)]
    assert buy_and_exit(bars, {}, 0, 99.7, 97.3)[1:3] == (99.7, 104.5)
    assert buy_and_exit(bars, {}, 0, 101.2, 97.3)[4] == 'open'

def test_order_expires_and_stop_at_following_open():
    bars = [('d4',101,108,98,96),('d5',94,106,94,105)]
    assert buy_and_exit(bars, {}, 0, 97.8, 97.3) is None
    assert buy_and_exit(bars, {}, 0, 100, 97.3)[2:] == (94,0,'closed',True)
    assert buy_and_exit(bars, {}, 0, 100, 97.3,True)[2] == 105.4

def test_website_and_historical_results():
    client = TestClient(app)
    assert '/klar-green-price' in client.get('/').text
    page = client.get('/klar-green-price')
    assert page.status_code == 200 and 'Grönt köp' in page.text
    data = client.get('/api/klar-green-price').json()
    assert data['usable'] == 629
    all_period = data['periods']['all']
    assert all_period['signals'] == 3657
    f = all_period['results']['0.25']
    assert [f[k][0]['filled'] for k in ('red','close','wick')] == [2070,1541,2098]
    assert f['close'][0]['net'] < 0 < f['close'][1]['net']

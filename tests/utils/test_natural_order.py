"""Names in the order a person reads them (utils/natural_order.py)."""

from utils.natural_order import natural_key


def test_natural_order_handles_letters_after_numbers():
    """Names such as "NGC 7000A" sort by their number first, then by the letter."""
    names = ['NGC 7000B', 'NGC 891', 'NGC 7000A', 'IC 5']
    assert sorted(names, key=natural_key) == ['IC 5', 'NGC 891', 'NGC 7000A', 'NGC 7000B']


def test_natural_order_accepts_any_text():
    """Names are free text: other digit characters and endless digit runs sort without being converted."""
    superscript, arabic = 'M ' + chr(0xB2), 'M ' + chr(0x0663)
    names = ['M ' + '9' * 5000, superscript, arabic, 'M 10', 'M 2', '']
    ordered = sorted(names, key=natural_key)
    assert ordered[0] == ''
    assert ordered.index('M 2') < ordered.index('M 10') < ordered.index(names[0])

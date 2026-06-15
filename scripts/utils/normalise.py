import re
import unicodedata
from unidecode import unidecode


_LEADING_INT = re.compile(r'^(\d+)')

_ABBREV = [
    (r'\bstr\.?\b', 'straat'),
    (r'\bav\.?\b', 'avenue'),
    (r'\bave\.?\b', 'avenue'),
    (r'\bbd\.?\b', 'boulevard'),
    (r'\bpl\.?\b', 'plein'),
    (r'\bgr\.?\b', 'grote'),
    (r'\bsq\.?\b', 'square'),
    (r'\br\.?\b', 'rue'),
]

_APARTMENT = re.compile(
    r'\b(box|bte|apt\.?|appartement)\b', re.IGNORECASE
)

_SLASH_BUS = re.compile(r'(\d+)/(\d+)')
_PUNCT = re.compile(r'[.,\-\(\)]')
_SPACES = re.compile(r'\s+')


def _expand_abbreviations(text: str) -> str:
    for pattern, replacement in _ABBREV:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def _normalise_house_number(house_number: str) -> str:
    hn = house_number.strip().lower()
    hn = _SLASH_BUS.sub(r'\1 bus \2', hn)
    hn = _APARTMENT.sub('bus', hn)
    return hn.strip()


def normalise_street(street: str) -> str:
    """
    Return a normalised street name only — no house number, no postcode.
    Same treatment as the street component of normalise_address().
    Used as the left-hand side of component-based KBO matching.
    """
    if not street:
        return ''
    text = unidecode(str(street)).lower()
    text = _expand_abbreviations(text)
    text = _PUNCT.sub(' ', text)
    text = _SPACES.sub(' ', text).strip()
    return text


def house_number_base(house_number: str) -> int | None:
    """
    Extract the leading integer from a house number string.
    '3A' → 3, '235/A' → 235, '10-12' → 10, 'z/n' → None, '' → None.
    Used for exact + near-exact house number comparison in component matching.
    """
    if not house_number:
        return None
    m = _LEADING_INT.match(str(house_number).strip())
    return int(m.group(1)) if m else None


def normalise_name(name: str) -> str:
    """
    Return a normalised venue name for fuzzy comparison.
    Applies the same unidecode + punctuation stripping as normalise_address,
    but without abbreviation expansion (names are not addresses).

    Examples:
        "L'Amnézia"         -> "l amnezia"
        "Café De Kroon"     -> "cafe de kroon"
        "Brasserie & Co."   -> "brasserie co"
        "'t Staminee"       -> "t staminee"
    """
    if not name:
        return ''
    text = unidecode(str(name)).lower()
    text = re.sub(r'[^a-z0-9\s]', ' ', text)   # strip non-alphanumeric
    text = _SPACES.sub(' ', text).strip()
    return text


def normalise_address(street: str, house_number: str, postcode: str) -> str:
    """
    Return a normalised matching key: "{street} {house_number} {postcode}".
    Applied to addresses from all sources before any comparison.
    """
    street = str(street) if street else ''
    house_number = str(house_number) if house_number else ''
    postcode = str(postcode) if postcode else ''

    # 1 + 2: lowercase + remove accents
    street = unidecode(street).lower()

    # 3: expand abbreviations
    street = _expand_abbreviations(street)

    # 5: remove punctuation
    street = _PUNCT.sub(' ', street)

    # 6 + 7: collapse spaces
    street = _SPACES.sub(' ', street).strip()

    # house number normalisation
    hn = _normalise_house_number(house_number)

    # 8: postcode — strip spaces, ensure 4-digit string
    pc = re.sub(r'\s+', '', postcode)
    pc = pc.zfill(4) if pc.isdigit() else pc

    return f"{street} {hn} {pc}".strip()


# -- unit tests ---------------------------------------------------------------

if __name__ == '__main__':
    cases = [
        # (street, house_number, postcode, expected_output)
        ('Hoofdstraat', '12A', '2000', 'hoofdstraat 12a 2000'),
        ('Str. De Mol', '5', '2018', 'straat de mol 5 2018'),
        ('Av. Louise', '10', '2000', 'avenue louise 10 2000'),
        ('Bd. du Roi', '3', '2060', 'boulevard du roi 3 2060'),
        ('Gr. Markt', '1', '2000', 'grote markt 1 2000'),
        ('Sq. Marie Curie', '7', '2030', 'square marie curie 7 2030'),
        ('Rue de la Loi', '16', '2000', 'rue de la loi 16 2000'),
        ('Lange Laan', '22', '2100', 'lange laan 22 2100'),
        ('Pl. Jorissen', '4', '2018', 'plein jorissen 4 2018'),
        # apartment notation
        ('Kerkstraat', '12 bus 3', '2000', 'kerkstraat 12 bus 3 2000'),
        ('Kerkstraat', '12/3', '2000', 'kerkstraat 12 bus 3 2000'),
        ('Kerkstraat', '12 box 3', '2000', 'kerkstraat 12 bus 3 2000'),
        ('Kerkstraat', '12 apt 3', '2000', 'kerkstraat 12 bus 3 2000'),
        ('Kerkstraat', '12 bte 3', '2000', 'kerkstraat 12 bus 3 2000'),
        # accents
        ('Rué des Héros', '9', '2050', 'rue des heros 9 2050'),
        ('Überstraße', '1', '2000', 'uberstrasse 1 2000'),
        # postcode zero-padding
        ('Dorpstraat', '5', '200', 'dorpstraat 5 0200'),
    ]

    passed = 0
    failed = 0
    for street, hn, pc, expected in cases:
        result = normalise_address(street, hn, pc)
        status = 'PASS' if result == expected else 'FAIL'
        if status == 'FAIL':
            failed += 1
            print(f"FAIL | input: ({street!r}, {hn!r}, {pc!r})")
            print(f"       expected: {expected!r}")
            print(f"       got:      {result!r}")
        else:
            passed += 1
            print(f"PASS | {result!r}")

    print(f"\n{passed} passed, {failed} failed")

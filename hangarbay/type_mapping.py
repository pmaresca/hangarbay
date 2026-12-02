"""Map FAA registry make/model text to ICAO aircraft type designators.

The registry describes aircraft by manufacturer and model strings
(``AIRBUS S A S`` / ``A321-271NX``, ``BOEING`` / ``737-8H4``). This module turns
those into ICAO Doc 8643 type designators (``A21N``, ``B738``) so registry
aircraft can be joined to ``aircraft_types``.

Matching runs in this order, first hit wins:

1. User overrides: ``<data_root>/sources/icao_type_overrides.csv`` (optional)
2. Seed exceptions: ``hangarbay/data/icao_type_exceptions.csv`` (exact model strings)
3. Rules: the ordered regex ``RULES`` below (systematic model families)

Both CSVs have the columns ``maker_group,model,icao_code,note``. ``maker_group``
is one of ``MAKER_GROUPS`` (or ``*`` for any maker); ``model`` is compared to
the normalized model (upper-cased, whitespace collapsed).

Coverage targets types in the FAA Aircraft Characteristics Database: airline,
regional and business aircraft, plus the common certificated GA, ag and warbird
families (Cessna, Piper, Beech, Mooney, Cirrus, ...). Helicopters, gliders,
balloons, drones and homebuilts aren't in the ACD and are left unmapped.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

# --- Maker groups ------------------------------------------------------------
# A registry maker string can belong to several groups (Textron builds both
# Citations and King Airs), and rules are only tried for the maker's groups.
MAKER_GROUPS: dict[str, re.Pattern] = {
    name: re.compile(pattern)
    for name, pattern in {
        "AIRBUS": r"^AIRBUS|^C SERIES AIRCRAFT",
        "BOEING": r"^BOEING",
        "DOUGLAS": r"DOUGLAS",
        "EMBRAER": r"EMBRAER|^YABORA",
        "BOMBARDIER": r"BOMBARDIER|CANADAIR|DE ?HAVILLAND|LEAR ?JET|^VIKING AIR",
        "CESSNA": r"^CESSNA|^TEXTRON",
        "BEECH": r"BEECH|^RAYTHEON|^HAWKER BEECHCRAFT|^TEXTRON",
        "BAE": r"^BRITISH AERO|^HAWKER SIDDELEY|^CORPORATE JETS|^BAE",
        "GULFSTREAM": r"GULFSTREAM|^GRUMMAN|^ISRAEL AIR|^ISRAEL AERO|^IAI\b",
        "DASSAULT": r"^DASSAULT",
        "ATR": r"^ATR\b|^AEROSPATIALE",
        "SAAB": r"^SAAB",
        "PILATUS": r"^PILATUS",
        "HONDA": r"^HONDA",
        "ECLIPSE": r"^ECLIPSE",
        "CIRRUS": r"^CIRRUS",
        "MITSUBISHI": r"^MITSUBISHI",
        "SHORT": r"^SHORT",
        "FAIRCHILD": r"^FAIRCHILD|^SWEARINGEN",
        "DORNIER": r"DORNIER",
        "CASA": r"^CONSTRUCCIONES AERONAUTICAS|^CASA\b",
        "COMMANDER": r"^ROCKWELL|^AERO COMMANDER|^TWIN COMMANDER|^GULFSTREAM AM|^COMMANDER AIRCRAFT",
        # ---- General aviation ----
        "PIPER": r"PIPER",
        "MOONEY": r"^MOONEY",
        "DIAMOND": r"^DIAMOND",
        "MAULE": r"^MAULE",
        "CHAMPION": r"AERONCA|CHAMPION|BELLANCA",
        "LUSCOMBE": r"LUSCOMBE|^SILVAIRE",
        "TAYLORCRAFT": r"TAYLORCRAFT",
        "STINSON": r"STINSON",
        "ERCOUPE": r"ERCOUPE|^ENGINEERING (?:&|AND) RESEARCH|^ALON\b|^FORNEY",
        "GLOBE": r"^GLOBE|^TEMCO|^UNIVERSAL",
        "NAVION": r"NAVION|^NORTH AMERICAN|^RYAN",
        "NORTH_AMERICAN": r"^NORTH AMERICAN|^CANADIAN CAR|^NOORDUYN",
        "GRUMMAN_AMERICAN": (r"GRUMMAN AMERICAN|^AMERICAN AVIATION|^AMERICAN$|^AMERICAN GENERAL"
                             r"|GULFSTREAM AMERICAN|^TIGER AIRCRAFT"),
        "AGCAT": r"GRUMMAN|SCHWEIZER",
        "AVIAT": r"^AVIAT|^CHRISTEN",
        "SOCATA": r"SOCATA|DAHER",
        "AIR_TRACTOR": r"^AIR TRACTOR",
        "QUEST": r"^QUEST|^KODIAK",
        "AEROSTAR": r"PIPER|^SMITH|^TED SMITH|^AEROSTAR AIRCRAFT",
        "LAKE": r"^LAKE\b|^CONSOLIDATED AERONAUTICS|^REVO",
        "ICON": r"^ICON\b",
        "FLIGHT_DESIGN": r"^FLIGHT DESIGN",
        "CZAW": r"^CZECH SPORT|^CZECH AIRCRAFT WORKS|^CZAW",
        "VANS": r"^VANS? AIRCRAFT|^VAN'S",
        "LANCAIR": r"LANCAIR|^COLUMBIA AIRCRAFT|^CESSNA",
        "PIAGGIO": r"PIAGGIO",
    }.items()
}


def maker_groups(maker: str | None) -> frozenset[str]:
    """Return the maker groups a registry manufacturer string belongs to."""
    if not maker:
        return frozenset()
    text = normalize_text(maker)
    return frozenset(name for name, pattern in MAKER_GROUPS.items() if pattern.search(text))


def normalize_text(value: str | None) -> str:
    """Upper-case, trim and collapse internal whitespace."""
    return re.sub(r"\s+", " ", (value or "").strip().upper())


# --- Rules -------------------------------------------------------------------

Resolver = str | Callable[[re.Match], str | None]


@dataclass(frozen=True)
class Rule:
    """A regex over the normalized model, tried only for makers in ``groups``.

    ``icao`` is a designator, or a function of the match returning one (or None
    to fall through to later rules). Patterns must match the whole model string.
    """

    name: str
    groups: frozenset[str]
    pattern: re.Pattern
    icao: Resolver

    def resolve(self, model: str) -> str | None:
        match = self.pattern.fullmatch(model)
        if not match:
            return None
        return self.icao(match) if callable(self.icao) else self.icao


def _rule(name: str, groups: str, pattern: str, icao: Resolver) -> Rule:
    return Rule(name, frozenset(groups.split()), re.compile(pattern), icao)


def _lookup(table: dict[str, str], group: int = 1) -> Callable[[re.Match], str | None]:
    return lambda m: table.get(m.group(group))


# Boeing customer codes: 737-8H4 is a 737-800 built for Southwest ("H4").
# Two characters, occasionally three (757-24APF), then an optional suffix. Not one: old
# two-digit customer codes like 727-25 (a 727-100) would read as series 2.
_CUST = r"[0-9A-Z]{2,3}"
_SUFFIX = r"(?:ER|LR|F|PF|SF|BCF|BDSF|C|QC|BBJ\d?)?(?: SERIES)?"
_ANY_SUFFIX = r"(?:[ -]?[A-Z0-9()/]+)*"  # tolerate trailing qualifiers like "(SL)" or " ECJ"

RULES: list[Rule] = [
    # ---- Boeing ----
    _rule("boeing_737_max", "BOEING", r"737-?([789]|10)(?: ?MAX(?: ?\d+)?)?|737-8200",
          lambda m: {"7": "B37M", "8": "B38M", "9": "B39M", "10": "B3XM"}.get(m.group(1) or "8")),
    _rule("boeing_737_classic_ng", "BOEING", rf"737-([1-9]){_CUST}{_SUFFIX}", lambda m: f"B73{m.group(1)}"),
    _rule("boeing_717", "BOEING DOUGLAS", rf"717-2{_CUST}", "B712"),
    _rule("boeing_707", "BOEING", rf"707-3{_CUST}{_SUFFIX}", "B703"),
    _rule("boeing_727", "BOEING", rf"727-([12]){_CUST}{_SUFFIX}", lambda m: f"B72{m.group(1)}"),
    _rule("boeing_747_lcf", "BOEING", r"747-4[0-9A-Z]*LCF", "BLCF"),
    _rule("boeing_747", "BOEING", rf"747-([1-48]){_CUST}{_SUFFIX}|747-(8)(?:F|I)?",
          lambda m: f"B74{m.group(1) or m.group(2)}"),
    _rule("boeing_757", "BOEING", rf"757-([23]){_CUST}{_SUFFIX}", lambda m: f"B75{m.group(1)}"),
    _rule("boeing_767", "BOEING", rf"767-([234]){_CUST}{_SUFFIX}", lambda m: f"B76{m.group(1)}"),
    _rule("boeing_777_lr_freighter", "BOEING", rf"777-?F(?:{_CUST})?|777-2{_CUST}(?:LR|LRF|F)", "B77L"),
    _rule("boeing_777_300er", "BOEING", rf"777-3{_CUST}ER", "B77W"),
    _rule("boeing_777", "BOEING", rf"777-([23]){_CUST}{_SUFFIX}|777-([89])",
          lambda m: f"B77{m.group(1) or m.group(2)}"),
    _rule("boeing_787", "BOEING", r"787-(8|9|10)(?:[0-9A-Z]{2})?",
          lambda m: {"8": "B788", "9": "B789", "10": "B78X"}[m.group(1)]),

    # ---- Airbus (A320 family: a trailing N on the engine code means NEO) ----
    _rule("airbus_a320_neo", "AIRBUS", r"A3(19|20|21)-?\d{3}NX?" + _ANY_SUFFIX,
          lambda m: {"19": "A19N", "20": "A20N", "21": "A21N"}[m.group(1)]),
    _rule("airbus_a320_ceo", "AIRBUS", r"A3(18|19|20|21)(?:-\d{3}[A-Z]?)?" + _ANY_SUFFIX,
          lambda m: f"A3{m.group(1)}"),
    _rule("airbus_a330_beluga_xl", "AIRBUS", r"A330-7\d{2}L?", "A337"),
    _rule("airbus_a330", "AIRBUS", r"A330-([2389])\d{2}[A-Z]?" + _ANY_SUFFIX,
          lambda m: f"A33{m.group(1)}"),
    _rule("airbus_a340", "AIRBUS", r"A340-([2356])\d{2}" + _ANY_SUFFIX, lambda m: f"A34{m.group(1)}"),
    _rule("airbus_a350", "AIRBUS", r"A350-(9\d{2}|1\d{3})" + _ANY_SUFFIX,
          lambda m: "A359" if m.group(1).startswith("9") else "A35K"),
    _rule("airbus_a380", "AIRBUS", r"A380-8\d{2}", "A388"),
    _rule("airbus_a300_600", "AIRBUS", r"A300 ?(?:B4|C4|F4)-6\d{2}[A-Z]*", "A306"),
    _rule("airbus_a300_b2_b4", "AIRBUS", r"A300 ?(?:B2|B4|C4|F4)-[12]\d{2}[A-Z]*", "A30B"),
    _rule("airbus_a310", "AIRBUS", r"A310-\d{3}[A-Z]*", "A310"),
    # A220 is certificated as the Bombardier BD-500
    _rule("airbus_a220", "AIRBUS BOMBARDIER", r"BD-500-1A1([01])|A220-([13])00",
          lambda m: "BCS1" if (m.group(1) == "0" or m.group(2) == "1") else "BCS3"),

    # ---- McDonnell Douglas ----
    _rule("douglas_md80", "DOUGLAS BOEING", r"(?:DC-9-8([1-378])|MD[- ]?8([1-378]))(?:\s?\(MD-8\d\))?",
          lambda m: f"MD8{m.group(1) or m.group(2)}"),
    _rule("douglas_md90", "DOUGLAS BOEING", r"MD[- ]?90(?:-\d{2})?", "MD90"),
    _rule("douglas_md11", "DOUGLAS BOEING", r"MD[- ]?11F?", "MD11"),
    _rule("douglas_dc10", "DOUGLAS BOEING", r"(?:DC|MD)-10-\d{2}F?", "DC10"),
    _rule("douglas_dc9", "DOUGLAS", r"DC-9-([135])\d[A-Z]*", lambda m: f"DC9{m.group(1)}"),
    _rule("douglas_dc8_70", "DOUGLAS", r"DC-8-7\d[A-Z]*", "DC87"),

    # ---- Embraer ----
    _rule("embraer_ejet", "EMBRAER", r"ERJ[ -]?(170|190)-([1-4])00" + _ANY_SUFFIX,
          lambda m: {
              ("170", "1"): "E170",
              # E175s in US service are long-wing; short-wing (E75S) is also code C
              ("170", "2"): "E75L",
              ("190", "1"): "E190",
              ("190", "2"): "E195",
              ("190", "3"): "E290",
              ("190", "4"): "E295",
          }.get((m.group(1), m.group(2)))),
    _rule("embraer_145xr", "EMBRAER", r"EMB-145XR", "E45X"),
    _rule("embraer_145", "EMBRAER", r"EMB-145[A-Z]*", "E145"),
    _rule("embraer_legacy_600", "EMBRAER", r"EMB-135BJ", "E35L"),
    _rule("embraer_135", "EMBRAER", r"EMB-135[A-Z]*", "E135"),
    _rule("embraer_bizjets", "EMBRAER", r"EMB-(500|505|545|550)",
          lambda m: {"500": "E50P", "505": "E55P", "545": "E545", "550": "E550"}[m.group(1)]),
    _rule("embraer_120", "EMBRAER", r"EMB-120[A-Z]*", "E120"),
    _rule("embraer_110", "EMBRAER", r"EMB-110[A-Z0-9]*", "E110"),

    # ---- Bombardier / Canadair / de Havilland Canada / Learjet ----
    _rule("bombardier_cl600", "BOMBARDIER", r"CL-600[- ](1A11|2A12|2B16|2B19|2C10|2C11|2D15|2D24|2E25)(?:\s?\(.*)?",
          _lookup({
              "1A11": "CL60", "2A12": "CL60", "2B16": "CL60",   # Challenger 600/601/604/605/650
              "2B19": "CRJ2",                                   # CRJ100/200/440
              "2C10": "CRJ7",                                   # CRJ700
              # CRJ550: a CRJ700 re-certified for 50 seats; listed under CRJ7 / IATA CR7
              "2C11": "CRJ7",
              "2D15": "CRJ9", "2D24": "CRJ9",                   # CRJ705, CRJ900
              "2E25": "CRJX",                                   # CRJ1000
          })),
    # BD-100-1A10 covers the Challenger 300 and 350 (ICAO CL30 / CL35); both are code B
    _rule("bombardier_challenger_300", "BOMBARDIER", r"BD-100-1A10(?: ?\((CL3[05])\))?",
          lambda m: m.group(1) or "CL30"),  # the Canadian register names the variant
    _rule("bombardier_global", "BOMBARDIER", r"BD-700-(1A10|1A11|2A12|2A13)",
          _lookup({"1A10": "GLEX", "1A11": "GL5T", "2A12": "GL7T", "2A13": "GL8T"})),
    # Boeing owned de Havilland Canada 1986-92, so some Dash 8s are registered under BOEING
    _rule("dhc_8", "BOMBARDIER BOEING", r"DHC-8-([1-4])\d{2}[A-Z]*",
          lambda m: {"1": "DH8A", "2": "DH8B", "3": "DH8C", "4": "DH8D"}[m.group(1)]),
    _rule("dhc_6", "BOMBARDIER", r"DHC-6(?:-\d{3}| SERIES \d{3})?(?: TWIN OTTER)?", "DHC6"),
    _rule("dhc_7", "BOMBARDIER", r"DHC-7(?:-\d{3})?", "DHC7"),
    _rule("learjet", "BOMBARDIER", r"(?:LEARJET |LJ-?)?(23|24|25|28|29|31|35|36|40|45|55|60|70|75)[A-Z]*",
          # Doc 8643 and the ACD list the Learjet 36 under LJ35
          lambda m: "LJ35" if m.group(1) == "36" else f"LJ{m.group(1)}"),

    # ---- Gulfstream (G-1159 series and G-number models) ----
    _rule("gulfstream_g1159", "GULFSTREAM", r"G-?1159([ABC]?)",
          _lookup({"": "GLF2", "B": "GLF2", "A": "GLF3", "C": "GLF4"})),
    _rule("gulfstream_gviii", "GULFSTREAM", r"GVIII-G(700|800)", lambda m: f"GA{m.group(1)[0]}C"),
    _rule("gulfstream_gvii", "GULFSTREAM", r"GVII-G(500|600)", lambda m: f"GA{m.group(1)[0]}C"),
    _rule("gulfstream_gvi", "GULFSTREAM", r"G-?VI(?: ?\(G650(?:ER)?\))?", "GLF6"),
    _rule("gulfstream_gv", "GULFSTREAM", r"G-?V(?:-SP)?(?: ?\(G5[05]0\))?", "GLF5"),
    _rule("gulfstream_giv", "GULFSTREAM", r"G-?IV(?:-SP|-X)?(?: ?\(G[34][05]0\))?", "GLF4"),

    # ---- Dassault Falcon ----
    _rule("dassault_falcon", "DASSAULT",
          r"(?:MYSTERE[- ])?(?:FAN JET )?FALCON (2000|900|7X|8X|6X|50|20|10)" + _ANY_SUFFIX,
          _lookup({"2000": "F2TH", "900": "F900", "7X": "FA7X", "8X": "FA8X", "6X": "FA6X",
                   "50": "FA50", "20": "FA20", "10": "FA10"})),

    # ---- Turboprops with model-number families ----
    _rule("atr_72", "ATR", r"ATR[ -]?72[ -](20[12]|21[12]A?)",
          lambda m: "AT76" if m.group(1).endswith("A") else ("AT72" if m.group(1).startswith("20") else "AT73")),
    _rule("atr_42", "ATR", r"ATR[ -]?42[ -](300|320|400|500|600)",
          _lookup({"300": "AT43", "320": "AT43", "400": "AT44", "500": "AT45", "600": "AT46"})),
    _rule("pilatus_pc12", "PILATUS", r"PC-12(?:/\d{2}[A-Z]?)?", "PC12"),
    _rule("saab_340", "SAAB", r"(?:SAAB )?(?:SF-?)?340[AB]?(?: ?PLUS)?", "SF34"),
    _rule("fairchild_metro", "FAIRCHILD", r"SA-?227-?[A-Z]{2}(?: ?\(.*)?", "SW4"),
    _rule("dornier_328", "DORNIER", r"(?:DORNIER )?328-(100|300)",
          lambda m: "D328" if m.group(1) == "100" else "J328"),
    _rule("dornier_228", "DORNIER", r"(?:DORNIER )?228-\d{3}", "D228"),
    _rule("casa_212", "CASA", r"(?:CASA-|C-)212-[0-9A-Z]+", "C212"),
    _rule("casa_cn235", "CASA", r"CN-235(?:-\d{3})?", "CN35"),
    _rule("shorts_330_360", "SHORT", r"(?:SHORTS )?SD-?3-?([36])0(?!.*SHERPA)(?:[- ].*)?",
          lambda m: f"SH3{m.group(1)}"),

    # ---- BAe / Hawker 125 series, 146, Jetstream ----
    _rule("bae_125", "BAE BEECH", r"(?:BAE |HS\.? ?)125[- ](?:SERIES )?(700|800|1000)[AB]?",
          lambda m: "H25C" if m.group(1) == "1000" else "H25B"),
    _rule("hawker_125", "BEECH", r"HAWKER (750|800|800XP|850XP|900XP|1000)",
          lambda m: "H25C" if m.group(1) == "1000" else "H25B"),
    _rule("bae_146", "BAE", r"(?:BAE )?146[- ](?:SERIES )?([123])00A?", lambda m: f"B46{m.group(1)}"),
    _rule("avro_rj", "BAE", r"(?:AVRO |BAE SYSTEMS )?(?:146[- ](?:SERIES )?)?-?RJ ?(70|85|100)A?",
          _lookup({"70": "RJ70", "85": "RJ85", "100": "RJ1H"})),
    _rule("bae_jetstream", "BAE", r"(?:BAE )?JETSTREAM (?:MODEL )?(31\d{2}|32\d{2}|41\d{2})",
          lambda m: {"31": "JS31", "32": "JS32", "41": "JS41"}[m.group(1)[:2]]),

    _rule("cessna_citation_named", "CESSNA",
          r"(500|501|510|525[ABC]?|550|551|S550|560|560XLS?|650|680A?|700|750) CITATION.*",
          _lookup({"500": "C500", "501": "C501", "510": "C510", "525": "C525", "525A": "C25A",
                   "525B": "C25B", "525C": "C25C", "550": "C550", "551": "C551", "S550": "C550",
                   "560": "C560", "560XL": "C56X", "560XLS": "C56X", "650": "C650",
                   "680": "C680", "680A": "C68A", "700": "C700", "750": "C750"})),

    # ==== General aviation ====================================================
    # Model strings come straight from the FAA registry; ICAO designators from
    # Doc 8643, preferring the ones the FAA ACD uses so the size join works.

    # ---- Cessna singles and twins (Citations/Caravans are in the exceptions CSV) ----
    _rule("cessna_120_140", "CESSNA", r"1([24])0A?", lambda m: f"C1{m.group(1)}0"),
    _rule("cessna_150_152", "CESSNA", r"(F?)(A?)15([02])[A-M]?",
          lambda m: ("A15" if m.group(2) else "C15") + m.group(3)),  # A150/A152 = Aerobat
    _rule("cessna_162", "CESSNA", r"162", "C162"),
    _rule("cessna_170", "CESSNA", r"170[AB]?", "C170"),
    _rule("cessna_172rg", "CESSNA", r"172RG", "C72R"),
    _rule("cessna_172", "CESSNA", r"(?:F|R|FR)?172[A-S]?", "C172"),     # incl. R172 Hawk XP
    _rule("cessna_175", "CESSNA", r"175[A-C]?", "C175"),
    _rule("cessna_177rg", "CESSNA", r"177RG", "C77R"),
    _rule("cessna_177", "CESSNA", r"177[AB]?", "C177"),
    _rule("cessna_180", "CESSNA", r"180[A-K]?", "C180"),
    _rule("cessna_182rg", "CESSNA", r"T?R182", "C82R"),
    _rule("cessna_182", "CESSNA", r"T?182[A-T]?", "C182"),
    _rule("cessna_185", "CESSNA", r"A?185[A-F]?", "C185"),
    _rule("cessna_188", "CESSNA", r"A?T?188[A-C]?", "C188"),
    _rule("cessna_190_195", "CESSNA", r"19[05][AB]?", "C195"),
    _rule("cessna_205", "CESSNA", r"205A?|210-5A?(?: ?\(205A?\))?", "C205"),
    _rule("cessna_206", "CESSNA", r"(?:U|P|T|TU|TP)?206[A-H]?", "C206"),
    _rule("cessna_207", "CESSNA", r"T?207A?", "C207"),
    _rule("cessna_210", "CESSNA", r"210[A-N]?", "C210"),
    _rule("cessna_t210", "CESSNA", r"T210[A-N]?", "T210"),
    _rule("cessna_p210", "CESSNA", r"P210[NR]?", "P210"),
    _rule("cessna_303", "CESSNA", r"T?303", "C303"),
    _rule("cessna_310", "CESSNA", r"T?310[A-R]?", "C310"),
    _rule("cessna_320", "CESSNA", r"320[A-F]?", "C320"),
    _rule("cessna_335", "CESSNA", r"335", "C335"),
    _rule("cessna_337", "CESSNA", r"[TP]?337[A-H]?", "C337"),
    _rule("cessna_340", "CESSNA", r"340A?", "C340"),
    _rule("cessna_401_402", "CESSNA", r"40[12][A-C]?", "C402"),
    _rule("cessna_404", "CESSNA", r"404", "C404"),
    _rule("cessna_414", "CESSNA", r"414A?", "C414"),
    _rule("cessna_421", "CESSNA", r"421[A-C]?", "C421"),
    _rule("cessna_ttx", "CESSNA", r"T240", "C240"),
    # Lancair/Columbia/Cessna LC40 (350 too) and LC41 (400)
    _rule("columbia_lc4x", "LANCAIR", r"LC-?4([012])-550FG", lambda m: "COL4" if m.group(1) == "1" else "COL3"),

    # ---- Piper ----
    _rule("piper_cub_j", "PIPER", r"J-?([2-5])[A-Z]?(?:-\d{2})?", lambda m: f"J{m.group(1)}"),
    _rule("piper_pa_singles", "PIPER",
          r"PA[- ]?(11|12|14|15|16|17|18|20|22|24|25|34|36|38|44)[A-Z]?(?:[- ][0-9A-Z]+)*",
          lambda m: f"PA{m.group(1)}"),
    _rule("piper_pa23_apache", "PIPER", r"PA[- ]?23(?:-1[56]0)?", "PA23"),
    _rule("piper_pa23_aztec", "PIPER", r"PA[- ]?23-2[35]0", "PA27"),
    _rule("piper_pa28rt_arrow4", "PIPER", r"PA[- ]?28RT-201T?", "P28T"),
    _rule("piper_pa28r_arrow", "PIPER", r"PA[- ]?28R-\d{3}T?", "P28R"),
    _rule("piper_pa28_dakota", "PIPER", r"PA[- ]?28-(?:201T|235|236)", "P28B"),
    _rule("piper_pa28", "PIPER", r"PA[- ]?28(?:-1\d{2})?", "P28A"),
    _rule("piper_pa30_39", "PIPER", r"PA[- ]?(?:30|39)(?:-\d{3})?", "PA30"),
    _rule("piper_cheyenne", "PIPER", r"PA[- ]?31T([123]?)",
          _lookup({"": "PAY2", "1": "PAY1", "2": "PAY2", "3": "PAT4"})),
    _rule("piper_navajo", "PIPER", r"PA[- ]?31(?:-3[1-5]\d)?", "PA31"),
    _rule("piper_pa32_turbo_lance_saratoga", "PIPER", r"PA[- ]?32R(?:T-300|-301)T", "P32T"),
    _rule("piper_pa32r", "PIPER", r"PA[- ]?32R(?:T)?-30[01]", "P32R"),
    _rule("piper_pa32", "PIPER", r"PA[- ]?32-(?:260|300|301|301T|301FT|301XTC)", "PA32"),
    _rule("piper_cheyenne_3_400", "PIPER", r"PA[- ]?42(-720R?|-1000)?",
          lambda m: "PAY4" if m.group(1) == "-1000" else "PAY3"),
    _rule("piper_pa46_turboprop", "PIPER", r"PA[- ]?46-?(?:500|600|701)TP", "P46T"),
    _rule("piper_pa46", "PIPER", r"PA[- ]?46R?-?3[15]0[PT]", "PA46"),
    _rule("aerostar", "AEROSTAR", r"(?:PIPER )?AEROSTAR 60[012][PE]?", "AEST"),

    # ---- Beech ----
    _rule("beech_musketeer_19", "BEECH", r"A23-19|19A|B19|M19A", "BE19"),
    _rule("beech_musketeer_23", "BEECH", r"[ABC]? ?23(?:-24|A)?", "BE23"),
    _rule("beech_sierra", "BEECH", r"[ABC]24R", "BE24"),
    _rule("beech_bonanza_33", "BEECH", r"(?:35-)?[A-H]?33[A-C]?", "BE33"),
    _rule("beech_bonanza_35", "BEECH", r"[A-V]?35[AB]?|35R", "BE35"),
    _rule("beech_bonanza_36_turbo", "BEECH", r"[AB]36TC", "BT36"),
    _rule("beech_bonanza_36", "BEECH", r"[AG]?36", "BE36"),
    _rule("beech_baron_55", "BEECH", r"(?:95-)?(?:[A-E]-?)?55(?: ?\(T-?42A\))?", "BE55"),
    _rule("beech_baron_58", "BEECH", r"G?58(?:P|PA|TC|TCA)?", "BE58"),
    _rule("beech_travel_air", "BEECH", r"[BD]?95A?", "BE95"),
    _rule("beech_duke", "BEECH", r"(?:[AB]-?)?60", "BE60"),
    _rule("beech_duchess", "BEECH", r"76", "BE76"),
    _rule("beech_skipper", "BEECH", r"77", "BE77"),
    _rule("beech_twin_bonanza", "BEECH", r"[A-J]?50", "BE50"),
    _rule("beech_queen_air_65", "BEECH", r"A?65", "BE65"),
    _rule("beech_queen_air_70", "BEECH", r"70", "BE70"),
    _rule("beech_queen_air_80", "BEECH", r"(?:65-)?[AB]?80", "BE80"),
    _rule("beech_king_air_u21", "BEECH", r"65-A90-[1-4]", "BE9L"),
    _rule("beech_king_air_100", "BEECH", r"[AB]?100", "BE10"),
    _rule("beech_99", "BEECH", r"(?:[ABC]-?)?99A?", "BE99"),
    _rule("beech_18", "BEECH", r"[CDEGH]18S?|C-45[A-Z]?|JRB-\d", "BE18"),
    _rule("beech_t34_mentor", "BEECH", r"[ABD]-?45|T-34[AB]?", "T34P"),

    # ---- Other GA singles and twins ----
    _rule("mooney_turbo", "MOONEY", r"M-?20(?:K|M|TN|V)", "M20T"),
    _rule("mooney_m20", "MOONEY", r"M-?20[A-HJLRSU]?", "M20P"),
    _rule("cirrus_sr20", "CIRRUS", r"SR-?20", "SR20"),
    _rule("cirrus_sr22t", "CIRRUS", r"SR-?22T", "S22T"),
    _rule("cirrus_sr22", "CIRRUS", r"SR-?22", "SR22"),
    _rule("diamond", "DIAMOND", r"DA ?-?(20|40|42|62)(?:-[AC]1)?" + _ANY_SUFFIX,
          _lookup({"20": "DV20", "40": "DA40", "42": "DA42", "62": "DA62"})),
    _rule("maule", "MAULE", r"(M|MX|MT|MXT)-?([4-7])-?\d*[A-Z]*",
          lambda m: (("MT" if "T" in m.group(1) else "M") + m.group(2))),
    _rule("champion_champ", "CHAMPION", r"(?:AERONCA )?7(?:AC|ACA|BCM|CCM|DC|EC|FC|JC)", "CH7A"),
    _rule("champion_citabria", "CHAMPION", r"7(?:ECA|GCAA|GCB|GCBA|GCBC|KCAB)", "CH7B"),
    _rule("bellanca_decathlon_scout", "CHAMPION", r"8(?:GCBC|GCBA|KCAB|KCBC)", "BL8"),
    _rule("aeronca_chief", "CHAMPION", r"11[ABC]C", "AR11"),
    _rule("bellanca_viking", "CHAMPION", r"17-3[01]A?(?:TC)?", "BL17"),
    _rule("luscombe_8", "LUSCOMBE", r"(?:LUSCOMBE )?8[A-F]?", "L8"),
    _rule("taylorcraft", "TAYLORCRAFT", r"(?:BC|BCS|BL|BF)-?(?:12)?-?(?:65|D|D1)?|F-?19", "TAYB"),
    _rule("stinson_108", "STINSON", r"108(?:-[1-5])?", "S108"),
    _rule("stinson_l5", "STINSON", r"L-?5[A-G]?", "L5"),
    _rule("ercoupe", "ERCOUPE", r"(?:ERCOUPE )?415-?(?:C|CD|D|E|G)|A-?2A?|F-?1A?", "ERCO"),
    _rule("globe_swift", "GLOBE", r"(?:GLOBE )?GC-?1[AB]?", "GC1"),
    _rule("navion", "NAVION", r"NAVION(?: [A-H])?|L-17[A-C]?", "NAVI"),
    _rule("north_american_t6", "NORTH_AMERICAN", r"(?:AT|T)-?6[A-Z]?|SNJ-?[2-6][A-Z]?|HARVARD.*", "T6"),
    _rule("north_american_t28", "NORTH_AMERICAN", r"T-?28[A-D]?", "T28"),
    _rule("north_american_p51", "NORTH_AMERICAN", r"[PF]-?51[A-HK]?", "P51"),
    _rule("grumman_american_aa1", "GRUMMAN_AMERICAN", r"AA-?1[ABC]?", "AA1"),
    _rule("grumman_american_aa5", "GRUMMAN_AMERICAN", r"AA-?5[AB]?|AG-?5B", "AA5"),
    _rule("grumman_american_ga7", "GRUMMAN_AMERICAN", r"GA-?7", "GA7"),
    _rule("grumman_ag_cat", "AGCAT", r"G-?164[A-D]?", "G164"),
    _rule("aviat_husky", "AVIAT", r"A-1[A-C]?(?:-\d{3})?", "HUSK"),
    _rule("socata_tbm", "SOCATA", r"TBM ?(700|850|9\d0)[A-Z]?",
          # The registry lists most TBM 850/9xx as "TBM 700" (same type certificate)
          lambda m: {"700": "TBM7", "850": "TBM8"}.get(m.group(1), "TBM9")),
    _rule("socata_tb", "SOCATA", r"TB[- ]?(10|20|21)(?: [A-Z]+)?",
          _lookup({"10": "TOBA", "20": "TB20", "21": "TB21"})),
    _rule("air_tractor", "AIR_TRACTOR", r"AT-?(30[12]|40[012]|50[1-4]|602|802)[AB]?",
          lambda m: {"301": "AT3P", "302": "AT3T", "400": "AT3T", "401": "AT3P", "402": "AT3T",
                     "501": "AT5P", "602": "AT6T", "802": "AT8T"}.get(m.group(1), "AT5T")),
    _rule("quest_kodiak", "QUEST", r"KODIAK 100(?: SERIES I{1,3})?", "KODI"),
    _rule("commander_112", "COMMANDER", r"112(?:A|B|TC|TCA)?", "AC11"),
    _rule("aero_commander_500", "COMMANDER", r"500(?:-?[AB])?", "AC50"),
    _rule("aero_commander_560", "COMMANDER", r"560[AEF]?", "AC56"),
    _rule("aero_commander_680fl", "COMMANDER", r"680FLP?", "AC6L"),
    _rule("aero_commander_680", "COMMANDER", r"680(?:E|F|FP)?", "AC68"),
    _rule("lake_buccaneer", "LAKE", r"(?:LAKE )?LA-?4(?:-\d{3})?", "LA4"),
    _rule("icon_a5", "ICON", r"A-?5", "A5"),
    _rule("flight_design_ct", "FLIGHT_DESIGN", r"CT(?:SW|LS)?", "FDCT"),
    _rule("czaw_sportcruiser", "CZAW", r"SPORTCRUISER|PIPER SPORT", "CRUZ"),
    _rule("vans_rv12", "VANS", r"RV-?12(?:IS)?", "RV12"),
    _rule("piaggio_avanti", "PIAGGIO", r"P-?180(?: AVANTI(?: II| EVO)?)?", "P180"),
    _rule("mitsubishi_mu2", "MITSUBISHI", r"MU-2B-\d{2}[A-Z]?", "MU2"),
    _rule("dhc_2_beaver", "BOMBARDIER", r"(?:BEAVER )?DHC-2(?:[ (].*)?", "DHC2"),
    _rule("dhc_3_otter", "BOMBARDIER", r"DHC-3(?:[ (].*)?", "DHC3"),
]

RULE_GROUPS = frozenset().union(*(r.groups for r in RULES))


# --- Exceptions CSV ----------------------------------------------------------

EXCEPTION_COLUMNS = ["maker_group", "model", "icao_code", "note"]
ICAO_DESIGNATOR_RE = re.compile(r"^[A-Z][A-Z0-9]{1,3}$")


@dataclass(frozen=True)
class TypeMatch:
    icao_code: str
    source: str  # "override" | "exception" | "rule"
    rule: str    # rule name, or "<file>:<line>" for CSV rows


def read_exceptions(path: str | Path | None = None) -> list[dict]:
    """Read an exceptions/overrides CSV. Defaults to the bundled seed file.

    Raises:
        ValueError: on unknown maker groups, malformed designators or duplicate keys.
    """
    if path is None:
        source = resources.files("hangarbay.data").joinpath("icao_type_exceptions.csv")
        label = "icao_type_exceptions.csv"
        text = source.read_text(encoding="utf-8")
    else:
        path = Path(path).expanduser()
        label = path.name
        text = path.read_text(encoding="utf-8")

    reader = csv.DictReader(line for line in text.splitlines() if not line.startswith("#"))
    missing = [c for c in EXCEPTION_COLUMNS[:3] if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"{label} is missing columns: {missing}")

    rows, seen = [], set()
    for line_no, row in enumerate(reader, start=2):
        group = normalize_text(row["maker_group"])
        model = normalize_text(row["model"])
        icao = normalize_text(row["icao_code"])
        if not model:
            continue
        if group != "*" and group not in MAKER_GROUPS:
            raise ValueError(f"{label}:{line_no}: unknown maker_group {group!r}")
        if not ICAO_DESIGNATOR_RE.match(icao):
            raise ValueError(f"{label}:{line_no}: invalid ICAO designator {icao!r}")
        if (group, model) in seen:
            raise ValueError(f"{label}:{line_no}: duplicate entry for {group} {model}")
        seen.add((group, model))
        rows.append({"maker_group": group, "model": model, "icao_code": icao,
                     "ref": f"{label}:{line_no}"})
    return rows


class TypeMapper:
    """Resolve (maker, model) pairs to ICAO designators."""

    def __init__(self, overrides_path: str | Path | None = None,
                 exceptions: Iterable[dict] | None = None):
        self._tables: list[tuple[str, dict[tuple[str, str], dict]]] = []
        if overrides_path is not None and Path(overrides_path).expanduser().exists():
            self._tables.append(("override", self._index(read_exceptions(overrides_path))))
        seed = read_exceptions() if exceptions is None else list(exceptions)
        self._tables.append(("exception", self._index(seed)))

    @staticmethod
    def _index(rows: Iterable[dict]) -> dict[tuple[str, str], dict]:
        return {(r["maker_group"], r["model"]): r for r in rows}

    def match(self, maker: str | None, model: str | None) -> TypeMatch | None:
        model_n = normalize_text(model)
        if not model_n:
            return None
        groups = maker_groups(maker)

        for source, table in self._tables:
            for group in (*sorted(groups), "*"):
                row = table.get((group, model_n))
                if row:
                    return TypeMatch(row["icao_code"], source, row["ref"])

        for rule in RULES:
            if rule.groups & groups:
                icao = rule.resolve(model_n)
                if icao:
                    return TypeMatch(icao, "rule", rule.name)
        return None


def map_make_model(maker: str | None, model: str | None) -> str | None:
    """Convenience wrapper: return the ICAO designator for one make/model, or None."""
    result = _default_mapper().match(maker, model)
    return result.icao_code if result else None


_DEFAULT_MAPPER: TypeMapper | None = None


def _default_mapper() -> TypeMapper:
    global _DEFAULT_MAPPER
    if _DEFAULT_MAPPER is None:
        _DEFAULT_MAPPER = TypeMapper()
    return _DEFAULT_MAPPER

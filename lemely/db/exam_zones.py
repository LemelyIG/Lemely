"""Cambridge administrative exam zones, and where each student's zone comes from.

Cambridge International publishes one exam timetable per administrative zone
(1-6) plus a separate UK timetable, so the same paper can sit on different days
in different places. A student says *where* they sit their exams; the zone is
derived from that here and nowhere else. The frontend reads this list from
``GET /api/reference`` and never keeps a copy.

Source: Cambridge International's administrative-zone lookup ("Country -
City" lists for zones 1-6), as reproduced in full at
https://cambridgepapers.net/caie-list-of-countries-according-to-administrative-zones
(checked 2026-11-29). Adjustments to that list, each deliberate:

* "Aland Islands" appears under every zone there, a copying artefact; it is
  placed in zone 3 with Finland.
* United Kingdom maps to ``"uk"``: Cambridge publishes a separate UK
  timetable, distinct from zone 3 where the list files London.
* A country whose listed cities all share one zone gets one entry keyed by its
  ISO 3166-1 alpha-2 code (``"EG"``). Only countries Cambridge splits across
  zones (United States, Canada, Indonesia, Greenland) get one entry per listed
  city, keyed ``"<ISO>-<city>"`` (``"US-chicago"``), with the city's time-zone
  region in its label so a student in another city of that region can find it.
* Hong Kong and Macau (listed as cities of China) get their own entries under
  their ISO codes, same zone as China, so they can be searched for by name.
* "Ascension Islands" and "Canary Islands" use the exceptionally reserved ISO
  codes ``"AC"`` and ``"IC"``; display names are modernised (Türkiye, North
  Macedonia, Vietnam).

Spot-checked against Cambridge's published guidance: Egypt, Saudi Arabia,
Qatar, Kuwait and Bahrain are zone 3; Pakistan, the UAE and Oman are zone 4.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal, get_args

if TYPE_CHECKING:
    from collections.abc import Mapping

#: A Cambridge administrative zone. ``"uk"`` is its own timetable.
ExamZone = Literal["1", "2", "3", "4", "5", "6", "uk"]

#: Every :data:`ExamZone`, in display order.
EXAM_ZONES: Final[tuple[ExamZone, ...]] = get_args(ExamZone)

#: :data:`EXAM_ZONES` as an SQL list, for ``CHECK ... IN (...)`` constraints.
EXAM_ZONES_SQL: Final = ", ".join(f"'{zone}'" for zone in EXAM_ZONES)


@dataclass(frozen=True, slots=True)
class ExamLocation:
    """One place a student can sit Cambridge exams, and its zone."""

    key: str
    """ISO 3166-1 alpha-2 code, or ``"<ISO>-<city>"`` for a split country."""
    country: str
    city: str | None
    """Set only for a country Cambridge splits across zones."""
    zone: ExamZone

    @property
    def label(self) -> str:
        """``"Egypt"``, or ``"United States · Chicago (Central time)"``."""
        return f"{self.country} · {self.city}" if self.city else self.country


_L = ExamLocation

#: Every location, keyed by :attr:`ExamLocation.key`, sorted by country then city.
EXAM_LOCATIONS: Final[Mapping[str, ExamLocation]] = MappingProxyType(
    {
        location.key: location
        for location in (
            _L("AF", "Afghanistan", None, "4"),
            _L("AX", "Åland Islands", None, "3"),
            _L("AL", "Albania", None, "3"),
            _L("DZ", "Algeria", None, "3"),
            _L("AD", "Andorra", None, "3"),
            _L("AO", "Angola", None, "3"),
            _L("AI", "Anguilla", None, "2"),
            _L("AG", "Antigua and Barbuda", None, "2"),
            _L("AR", "Argentina", None, "2"),
            _L("AM", "Armenia", None, "4"),
            _L("AW", "Aruba", None, "2"),
            _L("AC", "Ascension Island", None, "3"),
            _L("AU", "Australia", None, "5"),
            _L("AT", "Austria", None, "3"),
            _L("AZ", "Azerbaijan", None, "4"),
            _L("BS", "Bahamas", None, "2"),
            _L("BH", "Bahrain", None, "3"),
            _L("BD", "Bangladesh", None, "4"),
            _L("BB", "Barbados", None, "2"),
            _L("BY", "Belarus", None, "3"),
            _L("BE", "Belgium", None, "3"),
            _L("BZ", "Belize", None, "1"),
            _L("BJ", "Benin", None, "3"),
            _L("BM", "Bermuda", None, "2"),
            _L("BT", "Bhutan", None, "4"),
            _L("BO", "Bolivia", None, "2"),
            _L("BA", "Bosnia and Herzegovina", None, "3"),
            _L("BW", "Botswana", None, "3"),
            _L("BR", "Brazil", None, "2"),
            _L("IO", "British Indian Ocean Territory", None, "4"),
            _L("VG", "British Virgin Islands", None, "2"),
            _L("BN", "Brunei", None, "5"),
            _L("BG", "Bulgaria", None, "3"),
            _L("BF", "Burkina Faso", None, "3"),
            _L("BI", "Burundi", None, "3"),
            _L("KH", "Cambodia", None, "4"),
            _L("CM", "Cameroon", None, "3"),
            _L("CA-edmonton", "Canada", "Edmonton (Mountain time)", "1"),
            _L("CA-halifax", "Canada", "Halifax (Atlantic time)", "2"),
            _L("CA-montreal", "Canada", "Montreal (Eastern time)", "2"),
            _L("CA-st-johns", "Canada", "St John's (Newfoundland)", "2"),
            _L("CA-vancouver", "Canada", "Vancouver (Pacific time)", "1"),
            _L("CA-winnipeg", "Canada", "Winnipeg (Central time)", "1"),
            _L("IC", "Canary Islands", None, "3"),
            _L("CV", "Cape Verde", None, "2"),
            _L("KY", "Cayman Islands", None, "1"),
            _L("CF", "Central African Republic", None, "3"),
            _L("TD", "Chad", None, "3"),
            _L("CL", "Chile", None, "2"),
            _L("CN", "China", None, "5"),
            _L("CX", "Christmas Island", None, "4"),
            _L("CC", "Cocos (Keeling) Islands", None, "4"),
            _L("CO", "Colombia", None, "1"),
            _L("KM", "Comoros", None, "3"),
            _L("CR", "Costa Rica", None, "1"),
            _L("CI", "Côte d'Ivoire", None, "3"),
            _L("HR", "Croatia", None, "3"),
            _L("CU", "Cuba", None, "2"),
            _L("CW", "Curaçao", None, "2"),
            _L("CY", "Cyprus", None, "3"),
            _L("CZ", "Czechia", None, "3"),
            _L("CD", "Democratic Republic of the Congo", None, "3"),
            _L("DK", "Denmark", None, "3"),
            _L("DJ", "Djibouti", None, "3"),
            _L("DM", "Dominica", None, "2"),
            _L("DO", "Dominican Republic", None, "2"),
            _L("EC", "Ecuador", None, "1"),
            _L("EG", "Egypt", None, "3"),
            _L("SV", "El Salvador", None, "1"),
            _L("GQ", "Equatorial Guinea", None, "3"),
            _L("ER", "Eritrea", None, "3"),
            _L("EE", "Estonia", None, "3"),
            _L("SZ", "Eswatini", None, "3"),
            _L("ET", "Ethiopia", None, "3"),
            _L("FK", "Falkland Islands", None, "2"),
            _L("FO", "Faroe Islands", None, "3"),
            _L("FJ", "Fiji", None, "6"),
            _L("FI", "Finland", None, "3"),
            _L("FR", "France", None, "3"),
            _L("GF", "French Guiana", None, "2"),
            _L("PF", "French Polynesia", None, "1"),
            _L("TF", "French Southern Territories", None, "4"),
            _L("GA", "Gabon", None, "3"),
            _L("GM", "Gambia", None, "3"),
            _L("GE", "Georgia", None, "4"),
            _L("DE", "Germany", None, "3"),
            _L("GH", "Ghana", None, "3"),
            _L("GI", "Gibraltar", None, "3"),
            _L("GR", "Greece", None, "3"),
            _L("GL-danmarkshavn", "Greenland", "Danmarkshavn", "3"),
            _L("GL-ittoqqortoormiit", "Greenland", "Ittoqqortoormiit (Scoresbysund)", "2"),
            _L("GL-nuuk", "Greenland", "Nuuk (Godthåb)", "2"),
            _L("GL-pituffik", "Greenland", "Pituffik (Thule)", "2"),
            _L("GD", "Grenada", None, "2"),
            _L("GP", "Guadeloupe", None, "2"),
            _L("GU", "Guam", None, "5"),
            _L("GT", "Guatemala", None, "1"),
            _L("GG", "Guernsey", None, "3"),
            _L("GN", "Guinea", None, "3"),
            _L("GW", "Guinea-Bissau", None, "3"),
            _L("GY", "Guyana", None, "2"),
            _L("HT", "Haiti", None, "1"),
            _L("HN", "Honduras", None, "1"),
            _L("HK", "Hong Kong", None, "5"),
            _L("HU", "Hungary", None, "3"),
            _L("IS", "Iceland", None, "3"),
            _L("IN", "India", None, "4"),
            _L("ID-jakarta", "Indonesia", "Jakarta (Western Indonesia)", "4"),
            _L("ID-jayapura", "Indonesia", "Jayapura (Eastern Indonesia)", "5"),
            _L("ID-makassar", "Indonesia", "Makassar (Central Indonesia)", "5"),
            _L("IR", "Iran", None, "4"),
            _L("IQ", "Iraq", None, "3"),
            _L("IE", "Ireland", None, "3"),
            _L("IM", "Isle of Man", None, "3"),
            _L("IL", "Israel", None, "3"),
            _L("IT", "Italy", None, "3"),
            _L("JM", "Jamaica", None, "1"),
            _L("JP", "Japan", None, "5"),
            _L("JE", "Jersey", None, "3"),
            _L("JO", "Jordan", None, "3"),
            _L("KZ", "Kazakhstan", None, "4"),
            _L("KE", "Kenya", None, "3"),
            _L("KI", "Kiribati", None, "6"),
            _L("KW", "Kuwait", None, "3"),
            _L("KG", "Kyrgyzstan", None, "4"),
            _L("LA", "Laos", None, "4"),
            _L("LV", "Latvia", None, "3"),
            _L("LB", "Lebanon", None, "3"),
            _L("LS", "Lesotho", None, "3"),
            _L("LR", "Liberia", None, "3"),
            _L("LY", "Libya", None, "3"),
            _L("LI", "Liechtenstein", None, "3"),
            _L("LT", "Lithuania", None, "3"),
            _L("LU", "Luxembourg", None, "3"),
            _L("MO", "Macau", None, "5"),
            _L("MG", "Madagascar", None, "3"),
            _L("MW", "Malawi", None, "3"),
            _L("MY", "Malaysia", None, "5"),
            _L("MV", "Maldives", None, "4"),
            _L("ML", "Mali", None, "3"),
            _L("MT", "Malta", None, "3"),
            _L("MH", "Marshall Islands", None, "6"),
            _L("MQ", "Martinique", None, "2"),
            _L("MR", "Mauritania", None, "3"),
            _L("MU", "Mauritius", None, "4"),
            _L("YT", "Mayotte", None, "3"),
            _L("MX", "Mexico", None, "1"),
            _L("FM", "Micronesia", None, "5"),
            _L("MD", "Moldova", None, "3"),
            _L("MC", "Monaco", None, "3"),
            _L("MN", "Mongolia", None, "5"),
            _L("ME", "Montenegro", None, "3"),
            _L("MS", "Montserrat", None, "2"),
            _L("MA", "Morocco", None, "3"),
            _L("MZ", "Mozambique", None, "3"),
            _L("MM", "Myanmar", None, "4"),
            _L("NA", "Namibia", None, "3"),
            _L("NR", "Nauru", None, "6"),
            _L("NP", "Nepal", None, "4"),
            _L("NL", "Netherlands", None, "3"),
            _L("NC", "New Caledonia", None, "5"),
            _L("NZ", "New Zealand", None, "6"),
            _L("NI", "Nicaragua", None, "1"),
            _L("NE", "Niger", None, "3"),
            _L("NG", "Nigeria", None, "3"),
            _L("NF", "Norfolk Island", None, "6"),
            _L("KP", "North Korea", None, "5"),
            _L("MK", "North Macedonia", None, "3"),
            _L("MP", "Northern Mariana Islands", None, "5"),
            _L("NO", "Norway", None, "3"),
            _L("OM", "Oman", None, "4"),
            _L("PK", "Pakistan", None, "4"),
            _L("PW", "Palau", None, "5"),
            _L("PS", "Palestine", None, "3"),
            _L("PA", "Panama", None, "1"),
            _L("PG", "Papua New Guinea", None, "5"),
            _L("PY", "Paraguay", None, "2"),
            _L("PE", "Peru", None, "1"),
            _L("PH", "Philippines", None, "5"),
            _L("PN", "Pitcairn Islands", None, "1"),
            _L("PL", "Poland", None, "3"),
            _L("PT", "Portugal", None, "3"),
            _L("PR", "Puerto Rico", None, "2"),
            _L("QA", "Qatar", None, "3"),
            _L("CG", "Republic of the Congo", None, "3"),
            _L("RE", "Réunion", None, "4"),
            _L("RO", "Romania", None, "3"),
            _L("RU", "Russia", None, "4"),
            _L("RW", "Rwanda", None, "3"),
            _L("BL", "Saint Barthélemy", None, "2"),
            _L("SH", "Saint Helena", None, "3"),
            _L("KN", "Saint Kitts and Nevis", None, "2"),
            _L("LC", "Saint Lucia", None, "2"),
            _L("PM", "Saint Pierre and Miquelon", None, "2"),
            _L("VC", "Saint Vincent and the Grenadines", None, "2"),
            _L("SM", "San Marino", None, "3"),
            _L("ST", "São Tomé and Príncipe", None, "3"),
            _L("SA", "Saudi Arabia", None, "3"),
            _L("SN", "Senegal", None, "3"),
            _L("RS", "Serbia", None, "3"),
            _L("SC", "Seychelles", None, "4"),
            _L("SL", "Sierra Leone", None, "3"),
            _L("SG", "Singapore", None, "5"),
            _L("SK", "Slovakia", None, "3"),
            _L("SI", "Slovenia", None, "3"),
            _L("SB", "Solomon Islands", None, "5"),
            _L("SO", "Somalia", None, "3"),
            _L("ZA", "South Africa", None, "3"),
            _L("KR", "South Korea", None, "5"),
            _L("ES", "Spain", None, "3"),
            _L("LK", "Sri Lanka", None, "4"),
            _L("SD", "Sudan", None, "3"),
            _L("SR", "Suriname", None, "2"),
            _L("SE", "Sweden", None, "3"),
            _L("CH", "Switzerland", None, "3"),
            _L("SY", "Syria", None, "3"),
            _L("TW", "Taiwan", None, "5"),
            _L("TJ", "Tajikistan", None, "4"),
            _L("TZ", "Tanzania", None, "3"),
            _L("TH", "Thailand", None, "4"),
            _L("TL", "Timor-Leste", None, "5"),
            _L("TG", "Togo", None, "3"),
            _L("TO", "Tonga", None, "6"),
            _L("TT", "Trinidad and Tobago", None, "2"),
            _L("TN", "Tunisia", None, "3"),
            _L("TR", "Türkiye", None, "3"),
            _L("TM", "Turkmenistan", None, "4"),
            _L("TC", "Turks and Caicos Islands", None, "2"),
            _L("TV", "Tuvalu", None, "6"),
            _L("UG", "Uganda", None, "3"),
            _L("UA", "Ukraine", None, "3"),
            _L("AE", "United Arab Emirates", None, "4"),
            _L("GB", "United Kingdom", None, "uk"),
            _L("US-anchorage", "United States", "Anchorage (Alaska time)", "1"),
            _L("US-chicago", "United States", "Chicago (Central time)", "1"),
            _L("US-denver", "United States", "Denver (Mountain time)", "1"),
            _L("US-los-angeles", "United States", "Los Angeles (Pacific time)", "1"),
            _L("US-new-york", "United States", "New York (Eastern time)", "2"),
            _L("US-phoenix", "United States", "Phoenix (Arizona)", "1"),
            _L("VI", "United States Virgin Islands", None, "2"),
            _L("UY", "Uruguay", None, "2"),
            _L("UZ", "Uzbekistan", None, "4"),
            _L("VU", "Vanuatu", None, "5"),
            _L("VA", "Vatican City", None, "3"),
            _L("VE", "Venezuela", None, "2"),
            _L("VN", "Vietnam", None, "4"),
            _L("WF", "Wallis and Futuna", None, "6"),
            _L("EH", "Western Sahara", None, "3"),
            _L("YE", "Yemen", None, "3"),
            _L("ZM", "Zambia", None, "3"),
            _L("ZW", "Zimbabwe", None, "3"),
        )
    }
)

#: Where a student is assumed to sit exams until they say otherwise.
DEFAULT_EXAM_LOCATION: Final = "EG"

#: Egypt's zone, which every student has until they choose another location.
DEFAULT_EXAM_ZONE: Final[ExamZone] = EXAM_LOCATIONS[DEFAULT_EXAM_LOCATION].zone


__all__ = [
    "DEFAULT_EXAM_LOCATION",
    "DEFAULT_EXAM_ZONE",
    "EXAM_LOCATIONS",
    "EXAM_ZONES",
    "EXAM_ZONES_SQL",
    "ExamLocation",
    "ExamZone",
]

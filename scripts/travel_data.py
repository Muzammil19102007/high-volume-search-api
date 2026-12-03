"""Travel catalogue and deterministic tour generator for the seed scripts.

This module is pure Python: it never touches the database. It contains

* the catalogue of 150 real destinations in 30 countries,
* the rules that turn a tour *index* (1, 2, 3, ...) into one realistic tour.

Reproducibility rules (important for retry safety):

* Every tour gets its OWN random generator, seeded from the text
  ``"travel-seed:<seed>:<index>"``. Seeding ``random.Random`` with a string is
  deterministic across processes and machines (unlike the built-in ``hash()``,
  which is randomised per process).
* Because tour N never depends on tour N-1, the data does not change when the
  batch size changes or when a run is interrupted and resumed.
* If you change ANY rule or text template in this file, the same seed will
  produce different content. Existing rows will then be reported as conflicts
  by the seed script (they are never overwritten).
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from itertools import accumulate

# ---------------------------------------------------------------------------
# Defaults and limits
# ---------------------------------------------------------------------------

DEFAULT_COUNT = 120_000
DEFAULT_SEED = 20261201
DEFAULT_REFERENCE_DATE = date(2026, 12, 1)
DEFAULT_REFERENCE_PREFIX = "TRV"

MIN_PRICE = Decimal("3000.00")
MAX_PRICE = Decimal("350000.00")
MIN_DURATION = 2
MAX_DURATION = 21
MIN_CAPACITY = 5
MAX_CAPACITY = 50

CATEGORIES: tuple[str, ...] = (
    "Adventure",
    "Beach",
    "Cultural",
    "Wildlife",
    "Luxury",
    "Pilgrimage",
    "Family",
    "Honeymoon",
    "Heritage",
    "Wellness",
)

# Short codes used only to keep the catalogue below compact.
_CODES: dict[str, str] = {
    "AD": "Adventure",
    "BE": "Beach",
    "CU": "Cultural",
    "WI": "Wildlife",
    "LU": "Luxury",
    "PI": "Pilgrimage",
    "FA": "Family",
    "HO": "Honeymoon",
    "HE": "Heritage",
    "WE": "Wellness",
}

MONTH_NAMES: tuple[str, ...] = (
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
)  # fmt: skip  (fixed English names; strftime("%B") depends on the OS locale)


# ---------------------------------------------------------------------------
# Destination catalogue
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DestinationSpec:
    """One real travel destination and the things travellers do there."""

    name: str
    country: str
    region: str
    categories: tuple[str, ...]  # categories that make sense for this place
    attractions: tuple[str, ...]  # exactly the real sights used in text
    activities: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str]:
        """(country, name) - matches the unique constraint on destinations."""
        return (self.country, self.name)


# country -> list of (name, region, category codes, attractions, activities)
# Attractions and activities are separated with "|".
_RAW_CATALOGUE: dict[str, list[tuple[str, str, str, str, str]]] = {
    "India": [
        ("Jaipur", "Rajasthan", "CU HE FA LU", "Amber Fort|City Palace|Hawa Mahal", "heritage walk|bazaar shopping"),
        ("Udaipur", "Rajasthan", "HO LU HE", "City Palace Udaipur|Lake Pichola|Jag Mandir", "sunset boat ride|royal dinner"),
        ("Ranthambore", "Rajasthan", "WI HE", "Ranthambore Fort|Padam Talao|Ranthambore National Park", "tiger safari|fort trek"),
        ("Varanasi", "Uttar Pradesh", "PI CU HE", "Dashashwamedh Ghat|Kashi Vishwanath Temple|Sarnath", "Ganga aarti|sunrise boat ride"),
        ("Agra", "Uttar Pradesh", "HE CU HO", "Taj Mahal|Agra Fort|Mehtab Bagh", "sunrise Taj visit|Mughlai food walk"),
        ("Amritsar", "Punjab", "PI HE CU", "Golden Temple|Jallianwala Bagh|Wagah Border", "langar seva|border ceremony"),
        ("Rishikesh", "Uttarakhand", "AD WE PI", "Laxman Jhula|Triveni Ghat|Neelkanth Mahadev Temple", "river rafting|yoga session"),
        ("Jim Corbett", "Uttarakhand", "WI AD FA", "Corbett National Park|Dhikala Zone|Garjia Temple", "jeep safari|birdwatching"),
        ("Leh", "Ladakh", "AD CU PI", "Pangong Lake|Khardung La|Thiksey Monastery", "high-altitude trekking|monastery visit"),
        ("Manali", "Himachal Pradesh", "AD FA HO", "Solang Valley|Rohtang Pass|Hadimba Temple", "paragliding|snow trekking"),
        ("Darjeeling", "West Bengal", "FA HO WE", "Tiger Hill|Batasia Loop|Happy Valley Tea Estate", "toy train ride|tea tasting"),
        ("Kaziranga", "Assam", "WI AD", "Kaziranga National Park|Kohora Range|Brahmaputra River", "one-horned rhino safari|birdwatching"),
        ("Alleppey", "Kerala", "HO WE LU FA", "Vembanad Lake|Marari Beach|Alappuzha Backwaters", "houseboat cruise|Ayurvedic massage"),
        ("Munnar", "Kerala", "WE HO FA AD", "Eravikulam National Park|Mattupetty Dam|Tea Museum", "tea plantation walk|hill trekking"),
        ("Goa", "Konkan Coast", "BE FA HO LU", "Palolem Beach|Basilica of Bom Jesus|Fort Aguada", "water sports|spice plantation visit"),
        ("Hampi", "Karnataka", "HE CU", "Virupaksha Temple|Vittala Temple|Stone Chariot", "coracle ride|temple trail cycling"),
        ("Havelock Island", "Andaman and Nicobar Islands", "BE AD HO", "Radhanagar Beach|Elephant Beach|Kalapathar Beach", "scuba diving|snorkelling"),
        ("Rann of Kutch", "Gujarat", "CU AD HE", "White Rann|Kala Dungar|Dholavira", "salt desert sunset|handicraft village visit"),
        ("Gir National Park", "Gujarat", "WI", "Gir Forest|Devalia Safari Park|Kamleshwar Dam", "Asiatic lion safari|birdwatching"),
        ("Tirupati", "Andhra Pradesh", "PI HE", "Tirumala Venkateswara Temple|Sri Padmavathi Temple|Kapila Theertham", "darshan visit|temple trail"),
    ],
    "Nepal": [
        ("Kathmandu", "Bagmati Province", "CU PI HE", "Pashupatinath Temple|Boudhanath Stupa|Swayambhunath", "temple trail|Newari food walk"),
        ("Pokhara", "Gandaki Province", "AD WE FA", "Phewa Lake|World Peace Pagoda|Sarangkot", "paragliding|lakeside kayaking"),
        ("Chitwan", "Bagmati Province", "WI FA", "Chitwan National Park|Rapti River|Tharu Cultural Museum", "jungle jeep safari|canoe ride"),
        ("Annapurna Base Camp", "Gandaki Province", "AD", "Annapurna Base Camp|Machhapuchhre|Poon Hill", "teahouse trekking|sunrise viewpoint hike"),
        ("Lumbini", "Lumbini Province", "PI HE", "Maya Devi Temple|Ashoka Pillar|Sacred Garden", "meditation session|monastery visit"),
    ],
    "Sri Lanka": [
        ("Kandy", "Central Province", "CU PI HE", "Temple of the Tooth|Peradeniya Botanic Gardens|Kandy Lake", "Kandyan dance show|tea factory visit"),
        ("Galle", "Southern Province", "HE BE HO", "Galle Fort|Unawatuna Beach|Dutch Reformed Church", "rampart sunset walk|beach lounging"),
        ("Sigiriya", "Central Province", "HE AD CU", "Sigiriya Rock Fortress|Pidurangala Rock|Dambulla Cave Temple", "sunrise rock climb|village cycling"),
        ("Yala", "Southern Province", "WI", "Yala National Park|Kataragama Temple|Sithulpawwa Rock Temple", "leopard safari|birdwatching"),
        ("Ella", "Uva Province", "AD WE HO", "Nine Arch Bridge|Little Adam's Peak|Ravana Falls", "scenic train ride|tea trail hike"),
    ],
    "Thailand": [
        ("Phuket", "Andaman Coast", "BE FA LU HO", "Patong Beach|Big Buddha Phuket|Phang Nga Bay", "island hopping|snorkelling"),
        ("Bangkok", "Central Thailand", "CU FA HE", "Grand Palace|Wat Arun|Chatuchak Market", "river boat tour|street food crawl"),
        ("Chiang Mai", "Northern Thailand", "CU WE AD", "Doi Suthep|Chiang Mai Old City|Sunday Walking Street", "Thai cooking class|jungle zipline"),
        ("Krabi", "Andaman Coast", "BE AD HO", "Railay Beach|Phi Phi Islands|Tiger Cave Temple", "rock climbing|longtail boat ride"),
        ("Koh Samui", "Gulf of Thailand", "BE LU WE HO", "Chaweng Beach|Big Buddha Temple Samui|Ang Thong Marine Park", "spa retreat|sea kayaking"),
    ],
    "Indonesia": [
        ("Ubud", "Bali", "WE CU HO", "Tegallalang Rice Terraces|Sacred Monkey Forest|Ubud Palace", "yoga class|Balinese cooking class"),
        ("Nusa Penida", "Bali", "BE AD", "Kelingking Beach|Angel's Billabong|Broken Beach", "manta ray snorkelling|cliff viewpoint tour"),
        ("Yogyakarta", "Java", "HE CU", "Borobudur Temple|Prambanan Temple|Kraton Palace", "sunrise temple visit|batik workshop"),
        ("Komodo National Park", "East Nusa Tenggara", "WI AD", "Padar Island|Pink Beach|Komodo Island", "Komodo dragon trek|liveaboard snorkelling"),
        ("Lombok", "West Nusa Tenggara", "BE AD HO", "Gili Trawangan|Mount Rinjani|Kuta Mandalika Beach", "volcano trek|turtle snorkelling"),
    ],
    "Japan": [
        ("Tokyo", "Kanto", "CU FA LU", "Senso-ji Temple|Shibuya Crossing|Meiji Shrine", "sushi tasting|anime district walk"),
        ("Kyoto", "Kansai", "HE CU PI WE", "Fushimi Inari Shrine|Kinkaku-ji|Arashiyama Bamboo Grove", "tea ceremony|geisha district stroll"),
        ("Hakone", "Kanto", "WE LU HO", "Lake Ashi|Hakone Open-Air Museum|Owakudani Valley", "onsen stay|ropeway ride"),
        ("Hiroshima", "Chugoku", "HE CU PI", "Peace Memorial Park|Itsukushima Shrine|Hiroshima Castle", "Miyajima ferry ride|okonomiyaki workshop"),
        ("Sapporo", "Hokkaido", "AD FA", "Odori Park|Otaru Canal|Furano Lavender Fields", "ski day|craft beer tasting"),
    ],
    "United Arab Emirates": [
        ("Dubai", "Dubai", "LU FA AD", "Burj Khalifa|Dubai Mall|Palm Jumeirah", "desert safari|dhow cruise"),
        ("Abu Dhabi", "Abu Dhabi", "CU HE LU", "Sheikh Zayed Grand Mosque|Louvre Abu Dhabi|Qasr Al Watan", "mosque tour|corniche cycling"),
        ("Ras Al Khaimah", "Ras Al Khaimah", "AD BE", "Jebel Jais|Dhayah Fort|Al Marjan Island", "mountain zipline|beach resort day"),
        ("Fujairah", "Fujairah", "BE HE", "Al Bidyah Mosque|Fujairah Fort|Snoopy Island", "snorkelling|mountain drive"),
        ("Sharjah", "Sharjah", "CU HE FA", "Heart of Sharjah|Sharjah Aquarium|Al Noor Island", "heritage district walk|art museum visit"),
    ],
    "Turkey": [
        ("Istanbul", "Marmara", "CU HE FA", "Hagia Sophia|Blue Mosque|Grand Bazaar", "Bosphorus cruise|Turkish bath experience"),
        ("Cappadocia", "Central Anatolia", "AD HO CU", "Goreme Open-Air Museum|Uchisar Castle|Derinkuyu Underground City", "hot air balloon ride|valley hiking"),
        ("Pamukkale", "Aegean", "WE HE", "Hierapolis|Travertine Terraces|Cleopatra Pool", "thermal pool soak|ancient city walk"),
        ("Antalya", "Mediterranean", "BE FA HE", "Kaleici Old Town|Duden Waterfalls|Aspendos Theatre", "gulet cruise|beach day"),
        ("Ephesus", "Aegean", "HE CU", "Library of Celsus|Temple of Artemis|House of the Virgin Mary", "guided ruins walk|village market visit"),
    ],
    "Italy": [
        ("Rome", "Lazio", "HE CU PI", "Colosseum|Vatican Museums|Trevi Fountain", "Roman Forum walk|gelato tasting"),
        ("Venice", "Veneto", "HO CU LU", "St Mark's Basilica|Grand Canal|Rialto Bridge", "gondola ride|Murano glassblowing demo"),
        ("Florence", "Tuscany", "CU HE", "Uffizi Gallery|Florence Duomo|Ponte Vecchio", "Tuscan wine tasting|leather workshop"),
        ("Amalfi Coast", "Campania", "BE HO LU", "Positano|Ravello|Path of the Gods", "coastal boat tour|lemon grove visit"),
        ("Dolomites", "Trentino-Alto Adige", "AD WE FA", "Tre Cime di Lavaredo|Seceda|Lago di Braies", "alpine hiking|cable car ride"),
    ],
    "France": [
        ("Paris", "Ile-de-France", "CU HO LU FA", "Eiffel Tower|Louvre Museum|Montmartre", "Seine cruise|patisserie class"),
        ("Provence", "Provence-Alpes-Cote d'Azur", "WE HO CU", "Valensole Lavender Fields|Gordes|Pont du Gard", "perfume workshop|village market tour"),
        ("Nice", "Provence-Alpes-Cote d'Azur", "BE LU HO", "Promenade des Anglais|Old Town Nice|Castle Hill", "Riviera coastal drive|seafront cycling"),
        ("Mont Saint-Michel", "Normandy", "HE PI CU", "Mont Saint-Michel Abbey|Tidal Bay|Omaha Beach", "abbey tour|bay walk at low tide"),
        ("Chamonix", "Auvergne-Rhone-Alpes", "AD", "Mont Blanc|Aiguille du Midi|Mer de Glace", "cable car ride|glacier hike"),
    ],
    "Spain": [
        ("Barcelona", "Catalonia", "CU FA HE BE", "Sagrada Familia|Park Guell|La Rambla", "tapas tour|Gaudi architecture walk"),
        ("Seville", "Andalusia", "HE CU HO", "Alcazar of Seville|Plaza de Espana|Seville Cathedral", "flamenco show|tapas crawl"),
        ("Granada", "Andalusia", "HE CU", "Alhambra|Albaicin|Generalife Gardens", "palace tour|Arab bath experience"),
        ("Mallorca", "Balearic Islands", "BE FA LU HO", "Palma Cathedral|Serra de Tramuntana|Cala Formentor", "coastal cycling|sailing day"),
        ("Santiago de Compostela", "Galicia", "PI HE", "Cathedral of Santiago de Compostela|Praza do Obradoiro|Camino de Santiago", "pilgrim route walk|cathedral rooftop tour"),
    ],
    "Greece": [
        ("Santorini", "Cyclades", "HO LU BE", "Oia|Fira|Red Beach", "sunset caldera cruise|wine tasting"),
        ("Athens", "Attica", "HE CU FA", "Acropolis|Parthenon|Plaka", "ancient agora walk|Greek cooking class"),
        ("Mykonos", "Cyclades", "BE LU HO", "Little Venice|Paradise Beach|Mykonos Windmills", "yacht cruise|beach club day"),
        ("Crete", "Crete", "HE BE AD", "Knossos Palace|Samaria Gorge|Elafonissi Beach", "gorge hike|Cretan food tour"),
        ("Meteora", "Thessaly", "PI HE AD", "Great Meteoron Monastery|Varlaam Monastery|Roussanou Monastery", "monastery visit|rock climbing"),
    ],
    "Switzerland": [
        ("Interlaken", "Bernese Oberland", "AD HO FA", "Jungfraujoch|Lake Brienz|Harder Kulm", "paragliding|scenic train ride"),
        ("Zermatt", "Valais", "AD LU", "Matterhorn|Gornergrat|Five Lakes Trail", "glacier paradise visit|alpine skiing"),
        ("Lucerne", "Central Switzerland", "CU HO FA", "Chapel Bridge|Mount Pilatus|Lake Lucerne", "lake cruise|cogwheel train ride"),
        ("Lauterbrunnen", "Bernese Oberland", "WE AD", "Staubbach Falls|Trummelbach Falls|Murren", "valley walk|waterfall hike"),
        ("St. Moritz", "Graubunden", "LU WE", "Lake St. Moritz|Corviglia|Segantini Museum", "Glacier Express ride|spa day"),
    ],
    "United States": [
        ("New York City", "New York", "CU FA LU", "Statue of Liberty|Central Park|Times Square", "Broadway show|Brooklyn Bridge walk"),
        ("Grand Canyon", "Arizona", "AD WI", "Grand Canyon South Rim|Bright Angel Trail|Desert View Watchtower", "rim hike|helicopter flight"),
        ("Maui", "Hawaii", "BE HO AD", "Road to Hana|Haleakala Crater|Kaanapali Beach", "sunrise crater visit|Molokini snorkelling"),
        ("Yellowstone", "Wyoming", "WI AD", "Old Faithful|Grand Prismatic Spring|Hayden Valley", "wildlife spotting|geyser basin walk"),
        ("San Francisco", "California", "CU FA HE", "Golden Gate Bridge|Alcatraz Island|Fisherman's Wharf", "cable car ride|Napa wine day"),
    ],
    "Australia": [
        ("Sydney", "New South Wales", "CU FA BE", "Sydney Opera House|Bondi Beach|Sydney Harbour Bridge", "harbour cruise|coastal walk"),
        ("Cairns", "Queensland", "BE AD WI", "Great Barrier Reef|Daintree Rainforest|Kuranda Scenic Railway", "reef snorkelling|rainforest walk"),
        ("Melbourne", "Victoria", "CU FA", "Federation Square|Great Ocean Road|Queen Victoria Market", "laneway coffee tour|penguin parade visit"),
        ("Uluru", "Northern Territory", "CU AD HE", "Uluru|Kata Tjuta|Kings Canyon", "sunrise base walk|bush tucker tour"),
        ("Hobart", "Tasmania", "WI AD WE", "Mount Wellington|MONA Museum|Cradle Mountain", "wildlife sanctuary visit|coastal hike"),
    ],
    "Bhutan": [
        ("Paro", "Paro Valley", "PI AD CU", "Tiger's Nest Monastery|Paro Dzong|Kyichu Lhakhang", "monastery hike|archery lesson"),
        ("Thimphu", "Thimphu District", "CU HE", "Buddha Dordenma|Tashichho Dzong|Folk Heritage Museum", "festival visit|weaving workshop"),
        ("Punakha", "Punakha District", "PI HE", "Punakha Dzong|Chimi Lhakhang|Punakha Suspension Bridge", "river rafting|village walk"),
        ("Bumthang", "Bumthang District", "PI WE CU", "Jambay Lhakhang|Kurjey Lhakhang|Tamshing Monastery", "valley cycling|hot stone bath"),
    ],
    "Maldives": [
        ("North Male Atoll", "Kaafu Atoll", "BE LU HO", "Banana Reef|Kuda Huraa|Male Fish Market", "sandbank picnic|sunset dolphin cruise"),
        ("Baa Atoll", "Baa Atoll", "WI BE LU HO", "Hanifaru Bay|Baa Atoll Biosphere Reserve|Dharavandhoo", "manta ray snorkelling|sunset fishing trip"),
        ("South Ari Atoll", "Alif Dhaal Atoll", "WI BE", "Whale Shark Point|Fish Head|Maamigili Island", "whale shark snorkelling|scuba diving"),
        ("Lhaviyani Atoll", "Lhaviyani Atoll", "BE FA HO", "Kuredu Island|Hurawalhi Island|Lhaviyani Lagoon", "lagoon kayaking|reef snorkelling"),
    ],
    "Vietnam": [
        ("Hanoi", "Red River Delta", "CU HE FA", "Hoan Kiem Lake|Hanoi Old Quarter|Temple of Literature", "street food walk|water puppet show"),
        ("Ha Long Bay", "Quang Ninh", "AD BE HO", "Sung Sot Cave|Ti Top Island|Cat Ba Island", "overnight cruise|bay kayaking"),
        ("Hoi An", "Quang Nam", "HE CU HO", "Japanese Covered Bridge|Hoi An Ancient Town|An Bang Beach", "lantern making|tailor-made clothing fitting"),
        ("Ho Chi Minh City", "Southern Vietnam", "CU HE FA", "War Remnants Museum|Cu Chi Tunnels|Ben Thanh Market", "Mekong Delta day trip|scooter food tour"),
    ],
    "Cambodia": [
        ("Siem Reap", "Siem Reap Province", "HE CU", "Angkor Wat|Bayon Temple|Ta Prohm", "sunrise temple tour|tuk-tuk village ride"),
        ("Phnom Penh", "Phnom Penh Capital", "CU HE", "Royal Palace|Silver Pagoda|Central Market", "riverfront walk|cooking class"),
        ("Koh Rong", "Preah Sihanouk", "BE AD", "Koh Rong Beach|Otres Beach|Koh Rong Samloem", "island snorkelling|jungle trek"),
        ("Kampot", "Kampot Province", "WE CU", "Bokor Hill Station|Kampot Pepper Farms|Phnom Chhnork Cave", "river kayaking|pepper farm tasting"),
    ],
    "Malaysia": [
        ("Langkawi", "Kedah", "BE HO LU FA", "Langkawi Sky Bridge|Pantai Cenang|Kilim Karst Geoforest Park", "mangrove boat tour|cable car ride"),
        ("Kuala Lumpur", "Federal Territory", "CU FA", "Petronas Twin Towers|Batu Caves|Jalan Alor", "hawker food tour|skybridge visit"),
        ("Penang", "Penang", "HE CU", "George Town|Kek Lok Si Temple|Penang Hill", "street art walk|hawker food tour"),
        ("Kota Kinabalu", "Sabah", "AD WI", "Kinabalu Park|Tunku Abdul Rahman Park|Sepilok Orangutan Rehabilitation Centre", "island hopping|orangutan visit"),
    ],
    "Egypt": [
        ("Cairo", "Greater Cairo", "HE CU FA", "Pyramids of Giza|Egyptian Museum|Khan el-Khalili", "Nile dinner cruise|bazaar walk"),
        ("Luxor", "Upper Egypt", "HE CU", "Karnak Temple|Valley of the Kings|Luxor Temple", "hot air balloon ride|felucca ride"),
        ("Aswan", "Upper Egypt", "HE HO CU", "Philae Temple|Abu Simbel|Nubian Village", "felucca sail|Nubian village visit"),
        ("Sharm El Sheikh", "Sinai", "BE AD", "Ras Mohammed National Park|Naama Bay|Mount Sinai", "scuba diving|Mount Sinai sunrise hike"),
    ],
    "Kenya": [
        ("Masai Mara", "Narok County", "WI AD", "Masai Mara National Reserve|Mara River|Maasai Village", "game drive|hot air balloon safari"),
        ("Amboseli", "Kajiado County", "WI", "Amboseli National Park|Observation Hill|Olgulului Swamp", "elephant game drive|birdwatching"),
        ("Diani Beach", "Kwale County", "BE HO", "Diani Beach|Colobus Conservation|Kisite-Mpunguti Marine Park", "dhow sailing|dolphin watching"),
        ("Lake Nakuru", "Nakuru County", "WI", "Lake Nakuru National Park|Baboon Cliff|Makalia Falls", "flamingo watching|rhino tracking"),
    ],
    "Tanzania": [
        ("Serengeti", "Mara Region", "WI AD", "Serengeti National Park|Seronera Valley|Grumeti River", "Great Migration safari|balloon safari"),
        ("Ngorongoro", "Arusha Region", "WI", "Ngorongoro Crater|Lake Magadi|Olduvai Gorge", "crater game drive|Maasai boma visit"),
        ("Zanzibar", "Zanzibar", "BE HO CU HE", "Stone Town|Nungwi Beach|Jozani Forest", "spice farm tour|dhow cruise"),
        ("Kilimanjaro", "Kilimanjaro Region", "AD", "Mount Kilimanjaro|Machame Route|Moshi Town", "summit trek|coffee farm visit"),
    ],
    "South Africa": [
        ("Cape Town", "Western Cape", "CU AD BE FA", "Table Mountain|Cape of Good Hope|Robben Island", "cable car ride|wine estate tour"),
        ("Kruger National Park", "Limpopo", "WI", "Skukuza Rest Camp|Kruger Gate|Olifants Rest Camp", "Big Five safari|bush walk"),
        ("Garden Route", "Western Cape", "AD BE FA", "Knysna Heads|Tsitsikamma National Park|Plettenberg Bay", "bungee jump|whale watching"),
        ("Stellenbosch", "Western Cape", "LU WE HO", "Franschhoek|Stellenbosch Winelands|Vergelegen Estate", "wine tasting|vineyard picnic"),
    ],
    "Morocco": [
        ("Marrakech", "Marrakech-Safi", "CU HE HO LU", "Jemaa el-Fnaa|Majorelle Garden|Bahia Palace", "souk walk|hammam spa"),
        ("Fes", "Fes-Meknes", "HE CU", "Fes el-Bali|Al-Qarawiyyin|Chouara Tannery", "medina trail|pottery workshop"),
        ("Chefchaouen", "Tanger-Tetouan-Al Hoceima", "CU AD", "Blue Medina|Ras El Maa Waterfall|Spanish Mosque", "blue alley photo walk|Talassemtane hike"),
        ("Merzouga", "Draa-Tafilalet", "AD HO WE", "Erg Chebbi Dunes|Khamlia Village|Merzouga Lake", "camel trek|desert camp night"),
    ],
    "United Kingdom": [
        ("London", "England", "CU HE FA", "Tower of London|British Museum|Buckingham Palace", "West End show|Thames cruise"),
        ("Edinburgh", "Scotland", "HE CU", "Edinburgh Castle|Royal Mile|Arthur's Seat", "whisky tasting|castle tour"),
        ("Isle of Skye", "Scotland", "AD WI WE", "Fairy Pools|Old Man of Storr|Dunvegan Castle", "coastal hiking|seal watching cruise"),
        ("Lake District", "England", "WE AD FA", "Lake Windermere|Scafell Pike|Hill Top", "lakeside walk|steamer cruise"),
    ],
    "Iceland": [
        ("Reykjavik", "Capital Region", "CU FA", "Hallgrimskirkja|Harpa Concert Hall|Sun Voyager", "whale watching|northern lights tour"),
        ("Golden Circle", "Southern Iceland", "AD WE", "Thingvellir National Park|Geysir|Gullfoss", "Silfra snorkelling|geothermal bath visit"),
        ("Vik", "South Coast", "AD HO", "Reynisfjara Black Sand Beach|Skogafoss|Dyrholaey", "glacier hike|ice cave visit"),
        ("Blue Lagoon", "Reykjanes Peninsula", "WE LU HO", "Blue Lagoon Geothermal Spa|Gunnuhver Hot Springs|Reykjanes Lighthouse", "silica mud mask spa|lava field walk"),
    ],
    "Peru": [
        ("Cusco", "Cusco Region", "HE CU AD PI", "Plaza de Armas|Qorikancha|Sacsayhuaman", "Sacred Valley tour|Andean weaving visit"),
        ("Machu Picchu", "Cusco Region", "HE AD CU", "Machu Picchu Citadel|Huayna Picchu|Aguas Calientes", "Inca Trail trek|sunrise citadel visit"),
        ("Lima", "Lima Region", "CU FA", "Miraflores|Larco Museum|Huaca Pucllana", "ceviche workshop|coastal cycling"),
        ("Lake Titicaca", "Puno Region", "CU HE", "Uros Floating Islands|Taquile Island|Sillustani Tombs", "homestay on Amantani|reed boat ride"),
    ],
    "New Zealand": [
        ("Queenstown", "Otago", "AD HO LU", "Skyline Gondola|Lake Wakatipu|Shotover River", "bungee jump|jet boat ride"),
        ("Rotorua", "Bay of Plenty", "WE CU FA", "Te Puia|Redwoods Whakarewarewa Forest|Polynesian Spa", "Maori cultural evening|geothermal walk"),
        ("Milford Sound", "Southland", "AD WI HO", "Milford Sound|Mitre Peak|Fiordland National Park", "fjord cruise|sea kayaking"),
        ("Auckland", "Auckland", "FA CU", "Sky Tower|Waiheke Island|Auckland Domain", "vineyard tour|harbour ferry ride"),
    ],
    "Jordan": [
        ("Petra", "Ma'an Governorate", "HE AD CU", "Al-Khazneh Treasury|Monastery Ad Deir|The Siq", "Petra by night|canyon hike"),
        ("Wadi Rum", "Aqaba Governorate", "AD HO", "Wadi Rum Protected Area|Lawrence's Spring|Jebel Burdah", "jeep tour|desert camp night"),
        ("Dead Sea", "Balqa Governorate", "WE HO LU PI", "Dead Sea Shoreline|Mount Nebo|Bethany Beyond the Jordan", "mud spa treatment|floating experience"),
        ("Amman", "Amman Governorate", "CU HE", "Amman Citadel|Roman Theatre|Rainbow Street", "falafel food walk|souk visit"),
    ],
}  # fmt: skip


def _build_catalogue() -> tuple[DestinationSpec, ...]:
    """Convert the compact raw rows above into DestinationSpec objects."""
    specs: list[DestinationSpec] = []
    for country, rows in _RAW_CATALOGUE.items():
        for name, region, codes, attractions, activities in rows:
            specs.append(
                DestinationSpec(
                    name=name,
                    country=country,
                    region=region,
                    categories=tuple(_CODES[code] for code in codes.split()),
                    attractions=tuple(attractions.split("|")),
                    activities=tuple(activities.split("|")),
                )
            )
    return tuple(specs)


DESTINATIONS: tuple[DestinationSpec, ...] = _build_catalogue()

# ---------------------------------------------------------------------------
# Distribution settings (these make the data "uneven" like real bookings)
# ---------------------------------------------------------------------------

# How popular each country is with this agency (default 0.7).
COUNTRY_WEIGHT: dict[str, float] = {
    "India": 3.0, "Thailand": 1.2, "Maldives": 1.2, "United Arab Emirates": 1.1,
    "Indonesia": 1.1, "Nepal": 0.9, "Sri Lanka": 0.9, "Japan": 1.0,
    "Switzerland": 1.0, "Italy": 0.9, "France": 0.9, "Bhutan": 0.8,
}  # fmt: skip

# Price level of each country compared with India (1.0).
COUNTRY_PRICE_TIER: dict[str, float] = {
    "India": 1.0, "Nepal": 0.9, "Sri Lanka": 1.0, "Thailand": 1.1,
    "Indonesia": 1.1, "Vietnam": 1.0, "Cambodia": 1.0, "Malaysia": 1.1,
    "Egypt": 1.2, "Morocco": 1.2, "Jordan": 1.3, "Bhutan": 1.6,
    "Maldives": 2.0, "United Arab Emirates": 1.6, "Turkey": 1.4, "Japan": 1.9,
    "Kenya": 1.8, "Tanzania": 1.9, "South Africa": 1.6, "Peru": 1.6,
    "Italy": 2.0, "France": 2.1, "Spain": 1.9, "Greece": 1.8,
    "Switzerland": 2.6, "United Kingdom": 2.2, "Iceland": 2.5,
    "United States": 2.4, "Australia": 2.2, "New Zealand": 2.3,
}  # fmt: skip

CATEGORY_WEIGHT: dict[str, float] = {
    "Cultural": 15, "Adventure": 13, "Beach": 12, "Heritage": 11, "Family": 11,
    "Wildlife": 8, "Honeymoon": 8, "Wellness": 8, "Luxury": 7, "Pilgrimage": 7,
}  # fmt: skip

# Price per traveller per day in INR for a tier-1.0 country.
CATEGORY_DAILY_RATE: dict[str, int] = {
    "Adventure": 5200, "Beach": 5800, "Cultural": 4600, "Wildlife": 7500,
    "Luxury": 11000, "Pilgrimage": 3000, "Family": 5400, "Honeymoon": 8200,
    "Heritage": 4400, "Wellness": 7000,
}  # fmt: skip

# (minimum, most common, maximum) trip length in days.
DURATION_PROFILE: dict[str, tuple[int, int, int]] = {
    "Adventure": (5, 8, 14), "Beach": (3, 5, 10), "Cultural": (3, 6, 12),
    "Wildlife": (3, 5, 10), "Luxury": (4, 7, 15), "Pilgrimage": (2, 4, 10),
    "Family": (4, 6, 12), "Honeymoon": (4, 6, 12), "Heritage": (3, 5, 12),
    "Wellness": (3, 7, 14),
}  # fmt: skip

# (minimum, most common, maximum) group size.
CAPACITY_PROFILE: dict[str, tuple[int, int, int]] = {
    "Adventure": (6, 12, 24), "Beach": (8, 18, 35), "Cultural": (10, 22, 40),
    "Wildlife": (6, 10, 20), "Luxury": (5, 8, 14), "Pilgrimage": (15, 35, 50),
    "Family": (10, 24, 40), "Honeymoon": (5, 6, 12), "Heritage": (10, 22, 40),
    "Wellness": (6, 12, 20),
}  # fmt: skip

RATING_BIAS: dict[str, float] = {
    "Luxury": 0.15, "Pilgrimage": 0.10, "Wellness": 0.05, "Family": -0.05,
}  # fmt: skip

# Computed once at import time; the order of DESTINATIONS never changes.
_DESTINATION_CUM_WEIGHTS: tuple[float, ...] = ()


def _compute_destination_weights() -> tuple[float, ...]:
    position_in_country: dict[str, int] = {}
    weights: list[float] = []
    for spec in DESTINATIONS:
        position = position_in_country.get(spec.country, 0)
        position_in_country[spec.country] = position + 1
        # The first destination listed for a country is its flagship.
        weights.append(COUNTRY_WEIGHT.get(spec.country, 0.7) / (1 + 0.12 * position))
    return tuple(accumulate(weights))


_DESTINATION_CUM_WEIGHTS = _compute_destination_weights()

# ---------------------------------------------------------------------------
# Text building blocks
# ---------------------------------------------------------------------------

_FLAVOUR: dict[str, str] = {
    "Adventure": "adventure tour", "Beach": "beach holiday",
    "Cultural": "cultural journey", "Wildlife": "wildlife expedition",
    "Luxury": "luxury escape", "Pilgrimage": "pilgrimage tour",
    "Family": "family holiday", "Honeymoon": "honeymoon getaway",
    "Heritage": "heritage tour", "Wellness": "wellness retreat",
}  # fmt: skip

_ADJECTIVES = ("Classic", "Signature", "Essential", "Curated", "Ultimate", "Complete", "Discovery", "Best of")

_TITLE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "Adventure": (
        "{adj} {dest} Adventure: {act} and {a1}",
        "{days}-Day {dest} Adventure Expedition, {country}",
        "{country} Adrenaline Escape: {dest} {act}",
        "{adj} {dest} Active Adventure Tour: {a1} and {a2}",
    ),
    "Beach": (
        "{adj} {dest} Beach Escape: {a1} and {act}",
        "{days}-Day {dest} Beach Holiday, {country}",
        "{country} Coastal Getaway: {dest} {act}",
        "{dest} Sun, Sand and {act} Group Tour",
    ),
    "Cultural": (
        "{adj} {dest} Cultural Journey: {a1} and {a2}",
        "{days}-Day {dest} Cultural Immersion, {country}",
        "{country} Culture Trail: {dest} {act}",
        "{dest} Local Life and Traditions: {a1} to {a2}",
    ),
    "Wildlife": (
        "{adj} {dest} Wildlife Safari: {act}",
        "{days}-Day {dest} Wildlife Expedition, {country}",
        "{country} Nature and Wildlife Tour: {dest} {a1}",
        "{dest} Wildlife Encounters: {act} and {a1}",
    ),
    "Luxury": (
        "{adj} {dest} Luxury Escape: {a1} in Style",
        "{days}-Day Luxury {dest} Holiday, {country}",
        "{country} Private Luxury Retreat: {dest} {act}",
        "{dest} Five-Star Experience: {a1} and {a2}",
    ),
    "Pilgrimage": (
        "{adj} {dest} Pilgrimage Tour: {a1} and {a2}",
        "{days}-Day {dest} Spiritual Yatra, {country}",
        "{country} Sacred Journey: {dest} {act}",
        "{dest} Darshan and Devotion Group Tour",
    ),
    "Family": (
        "{adj} {dest} Family Holiday: {a1} and {act}",
        "{days}-Day {dest} Family Adventure, {country}",
        "{country} Family Fun Tour: {dest} {a1}",
        "{dest} Kid-Friendly Group Tour: {act} and {a2}",
    ),
    "Honeymoon": (
        "{adj} {dest} Honeymoon Package: {a1} and {act}",
        "{days}-Day Romantic {dest} Honeymoon, {country}",
        "{country} Couples Getaway: {dest} {act}",
        "{dest} Honeymoon Special: {a1} at Sunset",
    ),
    "Heritage": (
        "{adj} {dest} Heritage Walk: {a1} and {a2}",
        "{days}-Day {dest} Heritage Tour, {country}",
        "{country} Historic Trail: {dest} {a1}",
        "{dest} Historic Landmarks Tour: {a1} and {a3}",
    ),
    "Wellness": (
        "{adj} {dest} Wellness Retreat: {act} and {a1}",
        "{days}-Day {dest} Rejuvenation Retreat, {country}",
        "{country} Mind and Body Escape: {dest} {act}",
        "{dest} Wellness Getaway: {a1} and {a2}",
    ),
}

_INTRO_TEMPLATES = (
    "Join a small-group {flavour} in {dest}, {region}, {country}, built around {act1} and {act2}.",
    "This {days}-day {flavour} explores {dest} in {country} with {act1}, {act2} and expert local guides.",
    "Discover {dest} in {region}, {country} on a thoughtfully paced {flavour} featuring {act1} and {act2}.",
    "Our {flavour} to {dest}, {country} blends {act1} with {act2} for a memorable {days}-day itinerary.",
)

_ITINERARY_TEMPLATES = (
    "The itinerary covers {a1}, {a2} and {a3}.",
    "Day by day you will visit {a1}, then {a2}, before finishing at {a3}.",
    "Key stops include {a1} and {a2}, with an optional visit to {a3}.",
)

_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Adventure": ("trekking", "river rafting", "mountain biking", "paragliding", "camping", "rock climbing", "kayaking", "off-road drives"),
    "Beach": ("sunbathing", "snorkelling", "island hopping", "seaside resort", "water sports", "sunset cruise", "coastal views", "turquoise lagoon"),
    "Cultural": ("local cuisine", "folk performances", "artisan workshops", "temple visits", "street food", "festivals", "museums", "village homestay"),
    "Wildlife": ("safari", "game drive", "birdwatching", "nature reserve", "national park", "wildlife photography", "naturalist guide", "jungle lodge"),
    "Luxury": ("private transfers", "five-star hotels", "fine dining", "spa treatments", "butler service", "scenic flights", "suite upgrades", "concierge support"),
    "Pilgrimage": ("darshan", "sacred temples", "spiritual guidance", "evening aarti", "pilgrim stays", "ashram visit", "meditation", "holy rituals"),
    "Family": ("kid-friendly activities", "family rooms", "theme parks", "easy pace", "child discounts", "interactive workshops", "family-friendly meals", "safe sightseeing"),
    "Honeymoon": ("romantic dinners", "candlelight evenings", "private villa", "couples spa", "sunset views", "flower decoration", "honeymoon cake", "photo sessions"),
    "Heritage": ("UNESCO sites", "forts and palaces", "ancient ruins", "historic monuments", "architecture", "heritage walks", "museum visits", "storytelling guides"),
    "Wellness": ("yoga", "meditation", "Ayurveda", "spa therapies", "detox menus", "mindfulness", "healthy cuisine", "rejuvenation"),
}  # fmt: skip

_STAYS: dict[str, tuple[str, ...]] = {
    "Adventure": ("camps and mountain lodges", "comfortable 3-star hotels", "eco-lodges"),
    "Beach": ("beachfront resorts", "sea-view hotels", "boutique island stays"),
    "Cultural": ("heritage-style hotels", "family-run guesthouses", "comfortable 4-star hotels"),
    "Wildlife": ("jungle lodges", "safari camps", "eco-lodges near the reserve"),
    "Luxury": ("five-star hotels", "luxury suites", "designer boutique resorts"),
    "Pilgrimage": ("clean pilgrim-friendly hotels", "ashram-style stays", "comfortable 3-star hotels"),
    "Family": ("family suites", "child-friendly resorts", "comfortable 4-star hotels"),
    "Honeymoon": ("romantic boutique stays", "private pool villas", "sea-view couple suites"),
    "Heritage": ("restored heritage hotels", "palace-style stays", "comfortable 4-star hotels"),
    "Wellness": ("wellness resorts", "retreat cottages", "spa hotels"),
}

_MEALS = ("daily breakfast", "breakfast and dinner", "all meals")
_TRANSPORT = ("airport transfers", "private coach transfers", "local transport and entry tickets")
_LUXURY_TRANSPORT = ("private chauffeured transfers", "chauffeured airport transfers and scenic flights")

_FINAL_NOTES: dict[str, tuple[str, ...]] = {
    "Adventure": ("A moderate fitness level is recommended.", "Safety briefings and equipment are provided."),
    "Beach": ("Pack light clothing and sunscreen.", "Free time on the beach is built into the schedule."),
    "Cultural": ("Modest clothing is advised for religious sites.", "Local storytellers and guides enrich every stop."),
    "Wildlife": ("Early-morning drives give the best sightings.", "Binoculars and a naturalist guide are provided."),
    "Luxury": ("Every detail is arranged by a dedicated concierge.", "Tailored dining and spa options are available."),
    "Pilgrimage": ("Suitable for senior citizens and first-time pilgrims.", "Vegetarian meals are served throughout."),
    "Family": ("Suitable for children aged 5 and above.", "Rest breaks keep the pace comfortable for all ages."),
    "Honeymoon": ("Special couple moments are arranged along the way.", "Private time is kept free for the newlyweds."),
    "Heritage": ("Licensed historians lead each monument visit.", "Comfortable walking shoes are recommended."),
    "Wellness": ("Programmes suit beginners and experienced practitioners.", "A digital-detox schedule is encouraged."),
}


def _cap(text: str) -> str:
    """Capitalise the first letter of every word without touching the rest."""
    return " ".join(word[:1].upper() + word[1:] for word in text.split())


# ---------------------------------------------------------------------------
# The generated record
# ---------------------------------------------------------------------------

# Columns written by the seed script (generated columns and timestamps excluded).
INSERT_FIELDS: tuple[str, ...] = (
    "tour_reference", "destination_id", "title", "description", "category",
    "price", "currency", "duration_days", "start_date", "end_date",
    "group_capacity", "available_seats", "rating", "is_active",
)  # fmt: skip

# Fields compared when a reference already exists. Available seats, rating and
# active flag are excluded on purpose: a live system changes them (bookings,
# reviews, cancellations), and that must not look like a seed conflict.
FINGERPRINT_FIELDS: tuple[str, ...] = (
    "destination_id", "title", "description", "category", "price", "currency",
    "duration_days", "start_date", "end_date", "group_capacity",
)  # fmt: skip


@dataclass(frozen=True)
class GeneratedTour:
    """One generated tour, before it is given a destination_id."""

    reference: str
    destination_key: tuple[str, str]  # (country, name)
    title: str
    description: str
    category: str
    price: Decimal
    duration_days: int
    start_date: date
    end_date: date
    group_capacity: int
    available_seats: int
    rating: Decimal
    is_active: bool

    def as_row(self, destination_id: int) -> dict[str, object]:
        """Return the dictionary used for the INSERT statement."""
        return {
            "tour_reference": self.reference,
            "destination_id": destination_id,
            "title": self.title,
            "description": self.description,
            "category": self.category,
            "price": self.price,
            "currency": "INR",
            "duration_days": self.duration_days,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "group_capacity": self.group_capacity,
            "available_seats": self.available_seats,
            "rating": self.rating,
            "is_active": self.is_active,
        }

    def fingerprint(self, destination_id: int) -> tuple[object, ...]:
        """Values used to detect conflicting content for an existing reference."""
        row = self.as_row(destination_id)
        return tuple(row[name] for name in FINGERPRINT_FIELDS)


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def make_reference(prefix: str, index: int) -> str:
    """Return a reference such as TRV-000001 (6 digits, zero padded)."""
    return f"{prefix}-{index:06d}"


def _pick_duration(rng: random.Random, category: str) -> int:
    low, mode, high = DURATION_PROFILE[category]
    if rng.random() < 0.04:  # a few long "grand tours"
        value = rng.randint(15, MAX_DURATION)
    else:
        value = round(rng.triangular(low, high, mode))
    return min(max(value, MIN_DURATION), MAX_DURATION)


def _pick_capacity(rng: random.Random, category: str) -> int:
    low, mode, high = CAPACITY_PROFILE[category]
    value = round(rng.triangular(low, high, mode))
    return min(max(value, MIN_CAPACITY), MAX_CAPACITY)


def _pick_price(rng: random.Random, category: str, country: str, duration: int, capacity: int) -> Decimal:
    """Price in INR: rate x country tier x days, with noise and a soft ceiling."""
    raw = CATEGORY_DAILY_RATE[category] * COUNTRY_PRICE_TIER[country] * (duration**0.92)
    raw *= rng.lognormvariate(0.0, 0.28)
    raw *= 1.10 - capacity / 250  # bigger groups are slightly cheaper
    if raw > 250_000:  # compress the very top so prices do not pile up at the cap
        raw = 250_000 + (raw - 250_000) * 0.25
    rounded = int(raw / 100 + 0.5) * 100
    rounded = min(max(rounded, int(MIN_PRICE)), int(MAX_PRICE))
    return Decimal(rounded).quantize(Decimal("0.01"))


def _pick_available_seats(
    rng: random.Random, capacity: int, offset_days: int, is_active: bool, completed: bool
) -> int:
    """Tours that depart soon are fuller than tours far in the future."""
    if completed:
        alpha, beta = 6.0, 1.5
    elif not is_active:
        alpha, beta = 1.2, 4.0
    elif offset_days < 60:
        alpha, beta = 4.0, 2.0
    elif offset_days < 180:
        alpha, beta = 2.5, 3.0
    else:
        alpha, beta = 1.5, 4.0
    booked = round(capacity * rng.betavariate(alpha, beta))
    return capacity - min(max(booked, 0), capacity)


def _pick_rating(rng: random.Random, category: str) -> Decimal:
    if rng.random() < 0.04:  # brand-new tours without reviews
        return Decimal("0.0")
    value = 1.0 + 4.0 * rng.betavariate(7, 2) + RATING_BIAS.get(category, 0.0)
    value = min(max(value, 0.0), 5.0)
    return Decimal(f"{value:.1f}")


def _compose_text(
    rng: random.Random,
    destination: DestinationSpec,
    category: str,
    duration: int,
    capacity: int,
    start_date: date,
) -> tuple[str, str]:
    """Build the title and description from destination-specific facts."""
    a1, a2, a3 = rng.sample(destination.attractions, 3)
    act1, act2 = rng.sample(destination.activities, 2)
    adjective = rng.choice(_ADJECTIVES)
    title = rng.choice(_TITLE_TEMPLATES[category]).format(
        adj=adjective, dest=destination.name, country=destination.country,
        days=duration, a1=a1, a2=a2, a3=a3, act=_cap(act1),
    )  # fmt: skip

    keywords = rng.sample(_KEYWORDS[category], 3)
    transport = _LUXURY_TRANSPORT if category == "Luxury" else _TRANSPORT
    parts = [
        rng.choice(_INTRO_TEMPLATES).format(
            flavour=_FLAVOUR[category], dest=destination.name, region=destination.region,
            country=destination.country, days=duration, act1=act1, act2=act2,
        ),
        rng.choice(_ITINERARY_TEMPLATES).format(a1=a1, a2=a2, a3=a3),
        f"Highlights include {keywords[0]}, {keywords[1]} and {keywords[2]}.",
        f"The package includes {rng.choice(_STAYS[category])}, {rng.choice(_MEALS)} "
        f"and {rng.choice(transport)}.",
        f"Departing {MONTH_NAMES[start_date.month - 1]} {start_date.year}, the group is limited to "
        f"{capacity} travellers and led by a dedicated tour manager.",
        rng.choice(_FINAL_NOTES[category]),
    ]
    return title, " ".join(parts)


def generate_tour(
    index: int,
    seed: int = DEFAULT_SEED,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    prefix: str = DEFAULT_REFERENCE_PREFIX,
) -> GeneratedTour:
    """Generate tour number ``index`` (1-based). Same inputs -> identical tour."""
    rng = random.Random(f"travel-seed:{seed}:{index}")

    destination = rng.choices(DESTINATIONS, cum_weights=_DESTINATION_CUM_WEIGHTS, k=1)[0]
    category = rng.choices(
        destination.categories,
        weights=[CATEGORY_WEIGHT[name] for name in destination.categories],
        k=1,
    )[0]
    duration = _pick_duration(rng, category)
    capacity = _pick_capacity(rng, category)
    price = _pick_price(rng, category, destination.country, duration, capacity)

    # Mostly upcoming departures, with some recent/completed ones.
    offset_days = round(rng.triangular(-150, 540, 90))
    start_date = reference_date + timedelta(days=offset_days)
    end_date = start_date + timedelta(days=duration - 1)
    completed = end_date < reference_date

    is_active = rng.random() < (0.03 if completed else 0.95)
    available = _pick_available_seats(rng, capacity, offset_days, is_active, completed)
    rating = _pick_rating(rng, category)
    title, description = _compose_text(rng, destination, category, duration, capacity, start_date)

    return GeneratedTour(
        reference=make_reference(prefix, index),
        destination_key=destination.key,
        title=title,
        description=description,
        category=category,
        price=price,
        duration_days=duration,
        start_date=start_date,
        end_date=end_date,
        group_capacity=capacity,
        available_seats=available,
        rating=rating,
        is_active=is_active,
    )


def iter_tour_batches(
    count: int,
    batch_size: int,
    seed: int = DEFAULT_SEED,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    prefix: str = DEFAULT_REFERENCE_PREFIX,
) -> Iterator[list[GeneratedTour]]:
    """Yield lists of tours for indexes 1..count, ``batch_size`` at a time."""
    for first in range(1, count + 1, batch_size):
        last = min(first + batch_size - 1, count)
        yield [generate_tour(i, seed, reference_date, prefix) for i in range(first, last + 1)]

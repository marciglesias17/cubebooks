// Country catalog shared by CountrySelect, PhoneInput and Flag.
//
// COUNTRIES is a curated list: the most used countries for this app first
// (Andorra + neighbours + common trading partners), then the rest sorted
// alphabetically by Spanish name. Dial codes are stored compact ("+1242",
// never "+1 242") so prefix matching stays trivial.

export type Country = {
  /** ISO-3166 alpha-2 code, uppercase. */
  code: string;
  /** Country name in Spanish. */
  name: string;
  /** International dial prefix, e.g. "+376". */
  dial: string;
};

export const COUNTRIES: Country[] = [
  // --- Most used first ---------------------------------------------------------
  { code: "AD", name: "Andorra", dial: "+376" },
  { code: "ES", name: "España", dial: "+34" },
  { code: "FR", name: "Francia", dial: "+33" },
  { code: "PT", name: "Portugal", dial: "+351" },
  { code: "DE", name: "Alemania", dial: "+49" },
  { code: "GB", name: "Reino Unido", dial: "+44" },
  { code: "US", name: "Estados Unidos", dial: "+1" },
  { code: "IT", name: "Italia", dial: "+39" },
  // --- Rest, alphabetical by Spanish name ---------------------------------------
  { code: "AF", name: "Afganistán", dial: "+93" },
  { code: "AL", name: "Albania", dial: "+355" },
  { code: "AO", name: "Angola", dial: "+244" },
  { code: "SA", name: "Arabia Saudita", dial: "+966" },
  { code: "DZ", name: "Argelia", dial: "+213" },
  { code: "AR", name: "Argentina", dial: "+54" },
  { code: "AM", name: "Armenia", dial: "+374" },
  { code: "AU", name: "Australia", dial: "+61" },
  { code: "AT", name: "Austria", dial: "+43" },
  { code: "AZ", name: "Azerbaiyán", dial: "+994" },
  { code: "BS", name: "Bahamas", dial: "+1242" },
  { code: "BD", name: "Bangladés", dial: "+880" },
  { code: "BB", name: "Barbados", dial: "+1246" },
  { code: "BH", name: "Baréin", dial: "+973" },
  { code: "BE", name: "Bélgica", dial: "+32" },
  { code: "BZ", name: "Belice", dial: "+501" },
  { code: "BJ", name: "Benín", dial: "+229" },
  { code: "BY", name: "Bielorrusia", dial: "+375" },
  { code: "BO", name: "Bolivia", dial: "+591" },
  { code: "BA", name: "Bosnia y Herzegovina", dial: "+387" },
  { code: "BW", name: "Botsuana", dial: "+267" },
  { code: "BR", name: "Brasil", dial: "+55" },
  { code: "BN", name: "Brunéi", dial: "+673" },
  { code: "BG", name: "Bulgaria", dial: "+359" },
  { code: "BF", name: "Burkina Faso", dial: "+226" },
  { code: "BI", name: "Burundi", dial: "+257" },
  { code: "BT", name: "Bután", dial: "+975" },
  { code: "CV", name: "Cabo Verde", dial: "+238" },
  { code: "KH", name: "Camboya", dial: "+855" },
  { code: "CM", name: "Camerún", dial: "+237" },
  { code: "CA", name: "Canadá", dial: "+1" },
  { code: "QA", name: "Catar", dial: "+974" },
  { code: "TD", name: "Chad", dial: "+235" },
  { code: "CZ", name: "Chequia", dial: "+420" },
  { code: "CL", name: "Chile", dial: "+56" },
  { code: "CN", name: "China", dial: "+86" },
  { code: "CY", name: "Chipre", dial: "+357" },
  { code: "CO", name: "Colombia", dial: "+57" },
  { code: "KM", name: "Comoras", dial: "+269" },
  { code: "CG", name: "Congo", dial: "+242" },
  { code: "KP", name: "Corea del Norte", dial: "+850" },
  { code: "KR", name: "Corea del Sur", dial: "+82" },
  { code: "CI", name: "Costa de Marfil", dial: "+225" },
  { code: "CR", name: "Costa Rica", dial: "+506" },
  { code: "HR", name: "Croacia", dial: "+385" },
  { code: "CU", name: "Cuba", dial: "+53" },
  { code: "DK", name: "Dinamarca", dial: "+45" },
  { code: "DM", name: "Dominica", dial: "+1767" },
  { code: "EC", name: "Ecuador", dial: "+593" },
  { code: "EG", name: "Egipto", dial: "+20" },
  { code: "SV", name: "El Salvador", dial: "+503" },
  { code: "AE", name: "Emiratos Árabes Unidos", dial: "+971" },
  { code: "ER", name: "Eritrea", dial: "+291" },
  { code: "SK", name: "Eslovaquia", dial: "+421" },
  { code: "SI", name: "Eslovenia", dial: "+386" },
  { code: "EE", name: "Estonia", dial: "+372" },
  { code: "SZ", name: "Esuatini", dial: "+268" },
  { code: "ET", name: "Etiopía", dial: "+251" },
  { code: "PH", name: "Filipinas", dial: "+63" },
  { code: "FI", name: "Finlandia", dial: "+358" },
  { code: "FJ", name: "Fiyi", dial: "+679" },
  { code: "GA", name: "Gabón", dial: "+241" },
  { code: "GM", name: "Gambia", dial: "+220" },
  { code: "GE", name: "Georgia", dial: "+995" },
  { code: "GH", name: "Ghana", dial: "+233" },
  { code: "GD", name: "Granada", dial: "+1473" },
  { code: "GR", name: "Grecia", dial: "+30" },
  { code: "GT", name: "Guatemala", dial: "+502" },
  { code: "GN", name: "Guinea", dial: "+224" },
  { code: "GQ", name: "Guinea Ecuatorial", dial: "+240" },
  { code: "GW", name: "Guinea-Bisáu", dial: "+245" },
  { code: "GY", name: "Guyana", dial: "+592" },
  { code: "HT", name: "Haití", dial: "+509" },
  { code: "HN", name: "Honduras", dial: "+504" },
  { code: "HK", name: "Hong Kong", dial: "+852" },
  { code: "HU", name: "Hungría", dial: "+36" },
  { code: "IN", name: "India", dial: "+91" },
  { code: "ID", name: "Indonesia", dial: "+62" },
  { code: "IQ", name: "Irak", dial: "+964" },
  { code: "IR", name: "Irán", dial: "+98" },
  { code: "IE", name: "Irlanda", dial: "+353" },
  { code: "IS", name: "Islandia", dial: "+354" },
  { code: "IL", name: "Israel", dial: "+972" },
  { code: "JM", name: "Jamaica", dial: "+1876" },
  { code: "JP", name: "Japón", dial: "+81" },
  { code: "JO", name: "Jordania", dial: "+962" },
  { code: "KZ", name: "Kazajistán", dial: "+7" },
  { code: "KE", name: "Kenia", dial: "+254" },
  { code: "KG", name: "Kirguistán", dial: "+996" },
  { code: "KW", name: "Kuwait", dial: "+965" },
  { code: "LA", name: "Laos", dial: "+856" },
  { code: "LS", name: "Lesoto", dial: "+266" },
  { code: "LV", name: "Letonia", dial: "+371" },
  { code: "LB", name: "Líbano", dial: "+961" },
  { code: "LR", name: "Liberia", dial: "+231" },
  { code: "LY", name: "Libia", dial: "+218" },
  { code: "LI", name: "Liechtenstein", dial: "+423" },
  { code: "LT", name: "Lituania", dial: "+370" },
  { code: "LU", name: "Luxemburgo", dial: "+352" },
  { code: "MO", name: "Macao", dial: "+853" },
  { code: "MK", name: "Macedonia del Norte", dial: "+389" },
  { code: "MG", name: "Madagascar", dial: "+261" },
  { code: "MY", name: "Malasia", dial: "+60" },
  { code: "MW", name: "Malaui", dial: "+265" },
  { code: "MV", name: "Maldivas", dial: "+960" },
  { code: "ML", name: "Malí", dial: "+223" },
  { code: "MT", name: "Malta", dial: "+356" },
  { code: "MA", name: "Marruecos", dial: "+212" },
  { code: "MU", name: "Mauricio", dial: "+230" },
  { code: "MR", name: "Mauritania", dial: "+222" },
  { code: "MX", name: "México", dial: "+52" },
  { code: "MD", name: "Moldavia", dial: "+373" },
  { code: "MC", name: "Mónaco", dial: "+377" },
  { code: "MN", name: "Mongolia", dial: "+976" },
  { code: "ME", name: "Montenegro", dial: "+382" },
  { code: "MZ", name: "Mozambique", dial: "+258" },
  { code: "MM", name: "Myanmar", dial: "+95" },
  { code: "NA", name: "Namibia", dial: "+264" },
  { code: "NP", name: "Nepal", dial: "+977" },
  { code: "NI", name: "Nicaragua", dial: "+505" },
  { code: "NE", name: "Níger", dial: "+227" },
  { code: "NG", name: "Nigeria", dial: "+234" },
  { code: "NO", name: "Noruega", dial: "+47" },
  { code: "NZ", name: "Nueva Zelanda", dial: "+64" },
  { code: "OM", name: "Omán", dial: "+968" },
  { code: "NL", name: "Países Bajos", dial: "+31" },
  { code: "PK", name: "Pakistán", dial: "+92" },
  { code: "PA", name: "Panamá", dial: "+507" },
  { code: "PG", name: "Papúa Nueva Guinea", dial: "+675" },
  { code: "PY", name: "Paraguay", dial: "+595" },
  { code: "PE", name: "Perú", dial: "+51" },
  { code: "PL", name: "Polonia", dial: "+48" },
  { code: "PR", name: "Puerto Rico", dial: "+1787" },
  { code: "CF", name: "República Centroafricana", dial: "+236" },
  { code: "CD", name: "República Democrática del Congo", dial: "+243" },
  { code: "DO", name: "República Dominicana", dial: "+1809" },
  { code: "RW", name: "Ruanda", dial: "+250" },
  { code: "RO", name: "Rumanía", dial: "+40" },
  { code: "RU", name: "Rusia", dial: "+7" },
  { code: "WS", name: "Samoa", dial: "+685" },
  { code: "SM", name: "San Marino", dial: "+378" },
  { code: "SN", name: "Senegal", dial: "+221" },
  { code: "RS", name: "Serbia", dial: "+381" },
  { code: "SC", name: "Seychelles", dial: "+248" },
  { code: "SL", name: "Sierra Leona", dial: "+232" },
  { code: "SG", name: "Singapur", dial: "+65" },
  { code: "SY", name: "Siria", dial: "+963" },
  { code: "SO", name: "Somalia", dial: "+252" },
  { code: "LK", name: "Sri Lanka", dial: "+94" },
  { code: "ZA", name: "Sudáfrica", dial: "+27" },
  { code: "SD", name: "Sudán", dial: "+249" },
  { code: "SS", name: "Sudán del Sur", dial: "+211" },
  { code: "SE", name: "Suecia", dial: "+46" },
  { code: "CH", name: "Suiza", dial: "+41" },
  { code: "SR", name: "Surinam", dial: "+597" },
  { code: "TH", name: "Tailandia", dial: "+66" },
  { code: "TW", name: "Taiwán", dial: "+886" },
  { code: "TZ", name: "Tanzania", dial: "+255" },
  { code: "TJ", name: "Tayikistán", dial: "+992" },
  { code: "TL", name: "Timor Oriental", dial: "+670" },
  { code: "TG", name: "Togo", dial: "+228" },
  { code: "TT", name: "Trinidad y Tobago", dial: "+1868" },
  { code: "TN", name: "Túnez", dial: "+216" },
  { code: "TM", name: "Turkmenistán", dial: "+993" },
  { code: "TR", name: "Turquía", dial: "+90" },
  { code: "UA", name: "Ucrania", dial: "+380" },
  { code: "UG", name: "Uganda", dial: "+256" },
  { code: "UY", name: "Uruguay", dial: "+598" },
  { code: "UZ", name: "Uzbekistán", dial: "+998" },
  { code: "VU", name: "Vanuatu", dial: "+678" },
  { code: "VE", name: "Venezuela", dial: "+58" },
  { code: "VN", name: "Vietnam", dial: "+84" },
  { code: "YE", name: "Yemen", dial: "+967" },
  { code: "DJ", name: "Yibuti", dial: "+253" },
  { code: "ZM", name: "Zambia", dial: "+260" },
  { code: "ZW", name: "Zimbabue", dial: "+263" },
];

/** Look up a country by ISO code (case-insensitive). */
export function findByCode(code: string): Country | null {
  const cc = code.toUpperCase();
  return COUNTRIES.find((country) => country.code === cc) ?? null;
}

/**
 * Convert an ISO-3166 alpha-2 code to its flag emoji via regional-indicator
 * symbols ("AD" → 🇦🇩). Returns "" for anything that is not two ASCII letters.
 */
export function flagEmoji(code: string): string {
  const cc = code.toUpperCase();
  if (!/^[A-Z]{2}$/.test(cc)) return "";
  const codePoints = Array.from(cc, (ch) => 0x1f1e6 + (ch.charCodeAt(0) - 65));
  return String.fromCodePoint(...codePoints);
}

// Several countries share a dial code; when a match cannot be narrowed by a
// longer prefix, the conventional "owner" of the plain code wins.
const SHARED_DIAL_WINNERS: Record<string, string> = {
  "+1": "US", // NANP: US/Canada (islands carry 4-digit dials and match longer)
  "+7": "RU", // Russia/Kazakhstan
};

/** Strip separators and convert a leading "00" international prefix to "+". */
function normalizeDial(phone: string): string {
  const compact = phone.replace(/[\s\-().]/g, "");
  return compact.startsWith("00") ? `+${compact.slice(2)}` : compact;
}

/**
 * Best-match country for a phone number by longest dial prefix. Accepts "+"
 * and "00" international prefixes; returns null when nothing matches (e.g.
 * legacy free-text values without a prefix).
 */
export function findByDial(phone: string): Country | null {
  const normalized = normalizeDial(phone);
  if (!normalized.startsWith("+")) return null;

  let best: Country | null = null;
  for (const country of COUNTRIES) {
    if (normalized.startsWith(country.dial)) {
      if (!best || country.dial.length > best.dial.length) best = country;
    }
  }
  if (!best) return null;

  const winner = SHARED_DIAL_WINNERS[best.dial];
  return winner ? (findByCode(winner) ?? best) : best;
}

"""Sort a user agent into browser, script, bot or unknown, and name its family.

Only the family is stored (Firefox, python-requests, Googlebot), never the user agent string.
"""

import re
from functools import lru_cache

from .models import Event

# Crawlers, link previews, uptime monitors, AI fetchers and vulnerability scanners. "cubot" is a
# phone maker whose user agents contain "bot".
BOT_PATTERN = re.compile(
    r"(?<!cu)bot\b|bot[/_-]|crawl|spider|slurp|scrap(?:er|y)|archiv|ia_archiver|mediapartners|"
    r"facebookexternalhit|facebookcatalog|embedly|iframely|linkpreview|link preview|bingpreview|"
    r"skypeuripreview|^whatsapp/|slack-imgproxy|quora link|outbrain|"
    r"headless|phantomjs|lighthouse|pagespeed|gtmetrix|pingdom|uptime|statuscake|site24x7|"
    r"newrelicpinger|datadog|checkly|monitor|kube-probe|healthcheck|googlehc|elb-health|"
    r"validator|feedfetcher|google-inspectiontool|google-extended|google-safety|googleother|"
    r"chatgpt-user|oai-searchbot|claude-user|claude-searchbot|anthropic-ai|perplexity|ccbot|"
    r"cohere-ai|diffbot|bytespider|petalbot|yandex|baidu|sogou|yisou|seznam|qwant|"
    r"zgrab|masscan|nmap|nikto|sqlmap|wpscan|nuclei|censys|expanse|netcraft|shodan|"
    r"httrack|wget/.*spider|python-scrapy|colly|go-colly",
    re.IGNORECASE,
)

# Named crawler families, tried in order, for the bot's client name
BOT_FAMILIES = [
    (
        "Googlebot",
        r"googlebot|google-inspectiontool|googleother|mediapartners|google-extended|feedfetcher",
    ),
    ("Bingbot", r"bingbot|bingpreview|msnbot|adidxbot"),
    ("Applebot", r"applebot"),
    ("DuckDuckBot", r"duckduck"),
    ("YandexBot", r"yandex"),
    ("Baiduspider", r"baidu"),
    ("GPTBot", r"gptbot|chatgpt-user|oai-searchbot"),
    ("ClaudeBot", r"claudebot|claude-user|claude-searchbot|anthropic-ai"),
    ("PerplexityBot", r"perplexity"),
    ("CCBot", r"ccbot"),
    ("Bytespider", r"bytespider"),
    ("Amazonbot", r"amazonbot"),
    ("AhrefsBot", r"ahrefs"),
    ("SemrushBot", r"semrush"),
    ("MJ12bot", r"mj12bot"),
    ("DotBot", r"dotbot"),
    ("PetalBot", r"petalbot"),
    ("Facebook", r"facebookexternalhit|facebookcatalog|meta-externalagent"),
    ("Twitterbot", r"twitterbot"),
    ("LinkedInBot", r"linkedinbot"),
    ("Slackbot", r"slackbot|slack-imgproxy"),
    ("Discordbot", r"discordbot"),
    ("Headless browser", r"headless|phantomjs|lighthouse"),
    (
        "Uptime monitor",
        r"pingdom|uptime|statuscake|site24x7|newrelicpinger|datadog|checkly|monitor|"
        r"kube-probe|healthcheck|googlehc|elb-health",
    ),
    ("Scanner", r"zgrab|masscan|nmap|nikto|sqlmap|wpscan|nuclei|censys|expanse|netcraft|shodan"),
]

# Libraries and command-line tools; the first group of each pattern is not needed
SCRIPT_FAMILIES = [
    ("OpenAPI client", r"openapi-generator|swagger-codegen"),
    ("python-requests", r"python-requests"),
    ("python-httpx", r"python-httpx"),
    ("aiohttp", r"aiohttp"),
    ("python-urllib", r"python-urllib|python/\d"),
    ("curl", r"^curl/|libcurl"),
    ("wget", r"^wget/"),
    ("HTTPie", r"httpie"),
    ("R", r"^r \(|libcurl.*r-project|httr|^r/"),
    ("Julia", r"julia|http\.jl"),
    ("MATLAB", r"matlab"),
    ("Mathematica", r"wolfram|mathematica"),
    ("Postman", r"postmanruntime"),
    ("Insomnia", r"insomnia"),
    ("Node.js", r"node-fetch|undici|axios|^node"),
    ("Go", r"go-http-client"),
    ("Java", r"^java/|apache-httpclient|okhttp"),
    ("Ruby", r"^ruby|faraday|rest-client"),
    ("PowerShell", r"powershell"),
    ("Perl", r"libwww-perl"),
    ("Dart", r"^dart/"),
]

BROWSER_FAMILIES = [
    ("Edge", r"edg(?:e|a|ios)?/"),
    ("Opera", r"opr/|opera"),
    ("Samsung Internet", r"samsungbrowser"),
    ("Firefox", r"firefox/|fxios/"),
    ("Chrome", r"chrome/|crios/|chromium/"),
    ("Safari", r"safari/|applewebkit/"),
]

_COMPILED = {
    name: [(family, re.compile(pattern, re.IGNORECASE)) for family, pattern in families]
    for name, families in (
        ("bot", BOT_FAMILIES),
        ("script", SCRIPT_FAMILIES),
        ("browser", BROWSER_FAMILIES),
    )
}


def _family(kind, user_agent):
    for family, pattern in _COMPILED[kind]:
        if pattern.search(user_agent):
            return family
    return None


@lru_cache(maxsize=4096)
def classify(user_agent):
    """Return (agent, client) for a user agent string: agent is one of Event.AGENTS."""
    user_agent = (user_agent or "").strip()
    if not user_agent:
        return Event.UNKNOWN, ""
    if BOT_PATTERN.search(user_agent):
        return Event.BOT, _family("bot", user_agent) or "Other bot"
    script = _family("script", user_agent)
    if script:
        return Event.SCRIPT, script
    if user_agent.lower().startswith("mozilla/"):
        return Event.BROWSER, _family("browser", user_agent) or "Other browser"
    return Event.SCRIPT, "Other"

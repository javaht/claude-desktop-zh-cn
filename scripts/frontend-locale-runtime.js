// Claude Desktop localization runtime
const { aliases, gateway, contextWindow, desktopMessages, configHelp } = __CLAUDE_ZH_TEXT__;

function isPatchedLocale(locale) {
    return typeof locale === "string" && aliases.includes(locale.toLowerCase());
}

export function claudeZhModelDescription(description, locale) {
    if (typeof description !== "string" || !isPatchedLocale(locale)) return description;
    return description.replace(/^(\s*\d+(?:\.\d+)?\s*[KMG]\s+)context window(\s*)$/i, `$1${contextWindow}$2`);
}

export function claudeZhProviderName(locale, provider, original) {
    if (provider !== "gateway") return original;
    return isPatchedLocale(locale) ? gateway : provider[0].toUpperCase() + provider.slice(1);
}

export function claudeZhDeploymentName(locale, customName, provider, lookup) {
    return customName ?? claudeZhProviderName(locale, provider, lookup(provider));
}

export function claudeZhProfileProvider(locale, provider) {
    return provider === "gateway" && isPatchedLocale(locale) ? gateway : provider;
}

export function claudeZhConfigHelp(locale, text) {
    if (!configHelp || typeof locale !== "string" || isPatchedLocale(locale) || typeof text !== "string") {
        return text;
    }
    return Object.hasOwn(configHelp, text) ? configHelp[text] : text;
}

export function claudeZhBootstrapMessage(locale, id, supplied) {
    if (typeof supplied !== "string" || supplied === "" || typeof id !== "string" || !isPatchedLocale(locale)) {
        return supplied;
    }
    return Object.hasOwn(desktopMessages, id) ? desktopMessages[id] : supplied;
}

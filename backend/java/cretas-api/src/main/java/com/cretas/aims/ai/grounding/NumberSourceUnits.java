package com.cretas.aims.ai.grounding;

import com.cretas.aims.ai.grounding.FactoryNumberProvenance.NumberToken;

import java.math.BigDecimal;
import java.util.EnumSet;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Tracks dimension evidence only for exact values the answer labels as weight or money. */
final class NumberSourceUnits {
    enum Kind { WEIGHT, MONEY, OTHER, UNKNOWN }

    private static final String WEIGHT = "kg|千克|公斤|吨|t|kilograms?|chilogramm[oi]|tonnes?|tonnellat[ae]";
    private static final String MONEY = "元|人民币|[¥￥€]|yuan|rmb|cny|euros?|eur";
    private static final String GAP = "[\\p{Zs}\\t*\u0060]*";
    private static final int UNIT_FLAGS = Pattern.CASE_INSENSITIVE;
    private static final Pattern SUFFIX = Pattern.compile(
            GAP + "(?:(?<weight>" + WEIGHT + ")|(?<money>" + MONEY + "))(?!\\p{IsLatin})", UNIT_FLAGS);
    private static final Pattern PREFIX = Pattern.compile(
            "(?:(?<!\\p{IsLatin})(?:yuan|rmb|cny|euros?|eur)|人民币|[¥￥€])" + GAP + "$", UNIT_FLAGS);
    private static final Pattern COMPOUND = Pattern.compile(GAP + "(?:[/／]|每|(?:per|al|a)\\b)", UNIT_FLAGS);
    private static final Pattern WEIGHT_UNIT = Pattern.compile(WEIGHT, UNIT_FLAGS);
    private static final Pattern MONEY_UNIT = Pattern.compile(MONEY, UNIT_FLAGS);

    private final Map<BigDecimal, EnumSet<Kind>> exact = new TreeMap<>();

    static Kind answerKind(String answer, NumberToken token) {
        if (token.percent()) return Kind.OTHER;
        Matcher suffix = SUFFIX.matcher(answer).region(token.end(), answer.length());
        Kind kind = Kind.UNKNOWN;
        int unitEnd = token.end();
        if (suffix.lookingAt()) {
            kind = suffix.group("weight") != null ? Kind.WEIGHT : Kind.MONEY;
            unitEnd = suffix.end();
        }
        // Limit prefix matching to the area immediately around the number.
        int from = Math.max(0, token.start() - 24);
        Matcher prefix = PREFIX.matcher(answer).region(from, token.start()).useTransparentBounds(true);
        boolean hasCurrencyPrefix = prefix.find() && prefix.end() == token.start();
        if (kind == Kind.WEIGHT && hasCurrencyPrefix
                || COMPOUND.matcher(answer).region(unitEnd, answer.length()).lookingAt()) {
            return Kind.UNKNOWN;
        }
        return hasCurrencyPrefix ? Kind.MONEY : kind;
    }

    void expect(BigDecimal value, Kind kind) {
        if (kind == Kind.WEIGHT || kind == Kind.MONEY) {
            exact.computeIfAbsent(value, ignored -> EnumSet.noneOf(Kind.class));
        }
    }

    boolean hasExpectations() {
        return !exact.isEmpty();
    }

    void record(BigDecimal value, Object field, Map<?, ?> row) {
        EnumSet<Kind> kinds = exact.get(value);
        if (kinds != null) kinds.add(fieldKind(field, row));
    }

    void recordLength(BigDecimal length) {
        EnumSet<Kind> kinds = exact.get(length);
        if (kinds != null) kinds.add(Kind.OTHER);
    }

    boolean hasExactMatch(BigDecimal value) {
        EnumSet<Kind> kinds = exact.get(value);
        return kinds != null && !kinds.isEmpty();
    }

    boolean conflicts(BigDecimal value, Kind written) {
        EnumSet<Kind> kinds = exact.get(value);
        if (kinds == null || kinds.contains(Kind.UNKNOWN) || kinds.contains(written)) return false;
        return written == Kind.WEIGHT && kinds.contains(Kind.MONEY)
                || written == Kind.MONEY && kinds.contains(Kind.WEIGHT);
    }

    private static Kind fieldKind(Object field, Map<?, ?> row) {
        if (!(field instanceof String name)) return Kind.UNKNOWN;
        String key = name.toLowerCase(Locale.ROOT).replace("_", "");
        // Explicit field units may qualify a neutral field. A generic row unit
        // applies only to fields that describe the measured value or quantity.
        Kind named = kindByName(key);
        Kind explicit = unitKind(row.get(name + "Unit"));
        if (explicit == Kind.UNKNOWN) explicit = unitKind(row.get(name + "_unit"));
        if (explicit != Kind.UNKNOWN) {
            return named == Kind.UNKNOWN || named == Kind.OTHER || named == explicit ? explicit : Kind.UNKNOWN;
        }
        if (named == Kind.WEIGHT || named == Kind.MONEY) return named;
        if (key.endsWith("quantity") || key.endsWith("qty")
                || key.equals("value") || key.equals("measurement") || key.equals("reading")) {
            Kind rowUnit = unitKind(row.get("unit"));
            if (rowUnit != Kind.UNKNOWN) return rowUnit;
        }
        return named;
    }

    private static Kind kindByName(String key) {
        if (key.endsWith("weight") || key.endsWith("weightkg") || key.endsWith("weightton")
                || key.endsWith("weighttons")) return Kind.WEIGHT;
        if (key.endsWith("unitcost") || key.endsWith("unitprice")) return Kind.OTHER;
        if (key.endsWith("amount") || key.endsWith("amountyuan") || key.endsWith("amountrmb")
                || key.endsWith("revenue") || key.endsWith("profit") || key.endsWith("cost")) return Kind.MONEY;
        if (key.endsWith("count") || key.endsWith("quantity") || key.endsWith("qty")
                || key.endsWith("rate") || key.endsWith("ratio") || key.endsWith("percent")
                || key.endsWith("percentage") || key.endsWith("margin")) return Kind.OTHER;
        return Kind.UNKNOWN;
    }

    private static Kind unitKind(Object unit) {
        if (!(unit instanceof String text)) return Kind.UNKNOWN;
        String value = text.strip();
        if (WEIGHT_UNIT.matcher(value).matches()) return Kind.WEIGHT;
        if (MONEY_UNIT.matcher(value).matches()) return Kind.MONEY;
        return Kind.UNKNOWN;
    }
}

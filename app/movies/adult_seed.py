"""2.39.0 (section ט.2): the fixed list of TMDB keyword NAMES of the adult module, by category.

The names are resolved to TMDB keyword ids once (an exact name match only, see adult.resolve_keywords) and kept in
the table adult_keywords. Adding a name here adds it at the next refresh. The general keyword "adult" is NOT here on
purpose: it is on too many ordinary movies.
"""

SEED = {
    "core": ["erotic", "sex", "softcore", "sexploitation", "sex scene", "sexual tension", "sexual desire",
             "sexual attraction", "eroticism", "sensuality", "seduction"],
    "nude": ["nudity", "female nudity", "male nudity", "full frontal nudity", "topless", "topless female nudity", "nude",
             "nude scene", "skinny dipping", "nude beach"],
    "acts": ["sexual intercourse", "oral sex", "masturbation", "orgasm", "threesome", "orgy", "group sex", "swinger",
             "swingers", "one night stand", "casual sex", "sexuality", "sexual awakening", "sexual experimentation",
             "bisexuality"],
    "industry": ["pornography", "porn industry", "porn actor", "porn star", "stripper", "striptease", "strip club",
                 "prostitution", "prostitute", "call girl", "gigolo", "brothel", "peep show"],
    "fetish": ["bdsm", "fetish", "bondage", "sadomasochism", "dominatrix", "voyeur", "voyeurism", "exhibitionism",
               "peeping tom", "spanking", "lingerie"],
    "relations": ["affair", "adultery", "extramarital affair", "older woman younger man", "older man younger woman",
                  "love triangle"],
}

NEVER = {"adult"}          # too general: never used, not even as a fallback

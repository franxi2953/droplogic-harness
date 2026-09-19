"""Select official harnesses without changing the hardware agent's model catalog."""


def harness_for(profile):
    wire = profile.get("wire_api")
    if wire == "anthropic_messages":
        return "claude"
    if wire == "responses":
        return "codex"
    return None


def supported_profiles(profiles):
    return [{**p, "harness": harness_for(p)} for p in profiles if harness_for(p)]

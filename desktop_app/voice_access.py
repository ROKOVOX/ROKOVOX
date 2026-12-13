"""Voice access shared by live admission and session diagnostics."""

from live_e2e.dialogue_focus import trusted_named


def approved_character_routes(registry):
    return {key:registry.resolve(key).voice_id for key,item in registry.characters.items()
            if trusted_named(registry,key) and item.get('voice_id')
            and registry.resolve(key).source=='dedicated'
            and registry.resolve(key).voice_id}


def voice_access_diagnostic(registry,guard=None):
    routes=approved_character_routes(registry)
    profile=getattr(registry,'_profile',None)
    candidates=profile.data['assignments'] if profile is not None else registry.characters
    expected=[key for key in candidates if trusted_named(registry,key)]
    return dict(approved_character_count=len(routes),
        missing=[key for key in expected if key not in routes],
        blocked=[key for key,voice in routes.items() if guard is not None and voice not in guard.approved_voices],
        profile_status=getattr(registry,'profile_status','explicit_registry_snapshot'),
        source='canonical_registry_and_current_user_profile',per_video_personal_restriction=False)

def read_bool(env, key, default=False):
    raw = env.get(key)
    if raw is None:
        return default
    return bool(raw)

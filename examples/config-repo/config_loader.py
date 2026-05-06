from env_reader import read_bool


def load_config(env):
    return {
        "debug": read_bool(env, "DEBUG", default=False),
    }

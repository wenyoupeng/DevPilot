"""Official documented text model candidates; this is not an account entitlement list."""

MODELS_URL = "https://docs.bigmodel.cn/cn/guide/start/model-overview"
MODELS = (
    "glm-4.7-flash",
    "glm-4.5-flash",
    "glm-4.7",
    "glm-4.7-flashx",
    "glm-5",
    "glm-5.1",
    "glm-5.2",
    "glm-5.3",
    "glm-5.3-flash",
    "glm-5.3-flashx",
)


def documented_models():
    return [{"id": model, "name": model.upper()} for model in MODELS]

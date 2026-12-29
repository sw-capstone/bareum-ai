class EvalError(Exception):
    """측정을 중단해야 하는 문제."""


class InputError(EvalError):
    """정답·범위·예측 파일의 형식이나 내용이 잘못됐다."""


class SplitError(EvalError):
    """분할 보호 규칙에 걸렸다."""


class AmbiguousTieError(EvalError):
    """IoU가 같은 후보 중 어느 쪽을 배정하느냐에 따라 결과 숫자가 달라진다. 고르지 않고 중단한다."""

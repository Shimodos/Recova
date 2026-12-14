"""Первый вход в Garmin Connect.

    uv run python -m app.garmin.login

Email, пароль и (если включена) MFA-код вводятся в терминале. Пароль нигде не сохраняется:
в data/tokens/garmin_tokens.json попадают только токены, дальше они обновляются сами.
"""

import getpass
import sys

from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

from app.garmin.client import token_path


def main() -> int:
    print("Вход в Garmin Connect. Пароль не сохраняется — только токены в", token_path())
    email = input("Email: ").strip()
    password = getpass.getpass("Пароль: ")
    api = Garmin(email, password, prompt_mfa=lambda: input("Код MFA из письма/приложения: ").strip())
    try:
        api.login()
    except GarminConnectTooManyRequestsError:
        print("Garmin просит подождать: слишком много попыток входа. Повторите через несколько минут.")
        return 1
    except GarminConnectAuthenticationError as e:
        print(f"Не удалось войти: {e}")
        return 1
    finally:
        del password
    api.client.dump(token_path())
    print(f"Готово, аккаунт: {api.get_full_name()}. Токены сохранены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

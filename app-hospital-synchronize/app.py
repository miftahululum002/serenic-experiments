from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

import requests

from constant import (
    DEFAULT_LOGIN_PATH,
    DEFAULT_REFRESH_PATH,
    BATCH_DELAY_SECONDS,
    BATCH_SIZE,
    SAVE_PAYLOAD,
    SAVE_RESPONSE,
)
from libraries.api_request import ApiError, SyncClient
from utils.utility import (
    get_organization,
    load_encounter_ids,
    load_tokens,
    save_tokens,
    save_payload,
    save_response,
    get_uuid,
    get_timestamp_file,
    get_folder_date,
    normalize_filename,
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Login dan jalankan sinkronisasi organisasi Serenic."
    )
    result.add_argument(
        "--orgid", required=True, help="ID organisasi pada config/organization.csv"
    )
    result.add_argument(
        "--file",
        required=True,
        type=Path,
        help="Path CSV yang berisi kolom encounter_id",
    )
    result.add_argument(
        "--batch",
        type=int,
        default=BATCH_SIZE,
        help=f"Jumlah encounter per batch (default: {BATCH_SIZE})",
    )
    result.add_argument(
        "--delay",
        type=float,
        default=BATCH_DELAY_SECONDS,
        help=f"Jeda antar-batch dalam detik (default: {BATCH_DELAY_SECONDS})",
    )
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        if args.batch <= 0:
            raise ValueError("--batch harus lebih besar dari 0")
        if args.delay < 0:
            raise ValueError("--delay tidak boleh negatif")
        org = get_organization(args.orgid)
        if not org.api_url:
            raise ValueError(f"api_url organisasi {args.orgid!r} kosong")
        encounter_ids = load_encounter_ids(args.file)
        client = SyncClient(
            org,
            login_path=DEFAULT_LOGIN_PATH,
            sync_path=org.sync_endpoint,
            refresh_path=DEFAULT_REFRESH_PATH,
            token_path="data.accessToken",
            refresh_token_path="data.token",
            refresh_payload_key="refreshToken",
            on_tokens_changed=lambda t: save_tokens(org.id, t),
        )
        tokens = load_tokens(org.id)
        if tokens:
            client.restore_cookies(tokens)
        if tokens and tokens.is_expired():
            logging.info("Session tersimpan kedaluwarsa, mencoba refresh: %s", org.name)
            tokens = client.refresh_or_login(tokens)
        elif tokens:
            logging.info("Memakai session tersimpan: %s", org.name)
            client.current_tokens = tokens
        else:
            logging.info("Login: %s", org.name)
            tokens = client.login()
        logging.info("Total encounter yang diproses: %s", len(encounter_ids))
        pending = encounter_ids
        # Putaran kedua hanya berisi encounter yang gagal di putaran pertama.
        for attempt in (1, 2):
            if attempt > 1:
                logging.info("Mencoba ulang %s encounter yang gagal", len(pending))
                time.sleep(args.delay)
            failed: list[str] = []
            for index, encounter_id in enumerate(pending, start=1):
                logging.info(
                    "%s/%s, encounterId=%s",
                    index,
                    len(pending),
                    encounter_id,
                )
                if org.rule == "legacy":
                    request_payload = {"episodeId": encounter_id}
                else:
                    request_payload = {"organizationId": org.id, "encounterId": encounter_id}
                request_uuid = get_uuid()
                timestamp = get_timestamp_file()  # datetime.now().strftime("%Y%m%d%H%M%S")
                date_folder = get_folder_date()  # datetime.now().strftime("%Y%m%d")
                filename_encounter_id = normalize_filename(encounter_id)
                filename = (
                    Path(org.id)
                    / date_folder
                    / f"{filename_encounter_id}_{timestamp}_{request_uuid}.json"
                )
                if SAVE_PAYLOAD:
                    payload_path = save_payload(filename, request_payload)
                    logging.info("Payload tersimpan: %s", payload_path)
                try:
                    response = client.synchronize(tokens, request_payload)
                except (ApiError, requests.RequestException) as exc:
                    logging.error("encounterId=%s gagal: %s", encounter_id, exc)
                    failed.append(encounter_id)
                else:
                    if SAVE_RESPONSE:
                        response_path = save_response(filename, response)
                        logging.info("Response tersimpan: %s", response_path)
                tokens = client.current_tokens or tokens
                if index % args.batch == 0 and index < len(pending):
                    logging.info(
                        "Batch %s encounter selesai; menunggu %s detik",
                        args.batch,
                        args.delay,
                    )
                    time.sleep(args.delay)
            pending = failed
            if not pending:
                return 0
        logging.error(
            "%s encounter tetap gagal: %s", len(pending), ", ".join(pending)
        )
        return 1
    except (OSError, ValueError, ApiError) as exc:
        logging.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())

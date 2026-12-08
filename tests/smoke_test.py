"""Check that the built package installs and runs: its command, page and files,
and one terminal. The other tests are run with pytest."""

from helpers import (
    check_page_and_files,
    check_version,
    fetch,
    new_session,
    start_server,
    terminal_query,
    terminate,
    wait_for_screen,
)


def main():
    check_version()

    server, _, base = start_server()
    try:
        check_page_and_files(base)
        session = new_session(f"{base}u")

        def send(keys):
            return fetch(f"{base}u", terminal_query(session, keys, f=1))

        wait_for_screen(send, "echo marker$((40+2))\r", "marker42")
    finally:
        errors = terminate(server)[1].decode()
    assert "Traceback" not in errors, errors
    print("smoke test passed")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Rembayung Reservation Bot (Backdoor Edition) - Entry Point
==========================================================
Usage:
    python run.py

Launches one browser per user profile in config.USERS simultaneously.
Each bot runs in its own separate process for full isolation.
Make sure to edit config.py with your details before running.
"""

import multiprocessing

import config


def run_bot_for_user(user):
    """Run the bot for a single user profile (runs in its own process)."""
    from bot import RembayungBot

    bot = RembayungBot(user)
    bot.run()


def main():
    mode = "Monitoring alerts" if getattr(config, "MONITOR_ONLY", False) else "Auto-booking"

    print()
    print("  =====================================================")
    print("    Rembayung Reservation Bot")
    print("    Backdoor Edition")
    print(f"    Mode: {mode}")
    print("  -----------------------------------------------------")
    print("    1. Edit config.py with your details")
    print("    2. Bot opens the gateway restaurant page")
    print("    3. Bot swaps API key to the target restaurant")
    if getattr(config, "MONITOR_ONLY", False):
        print("    4. Bot monitors slots and alerts when a match appears")
        print("    5. Browser stays open on the matching slot")
    else:
        print("    4. Bot auto-fills date, pax, and contact info")
        print("    5. You enter card details at payment step")
    print("  =====================================================")
    print()

    users = config.USERS
    print(f"  Launching {len(users)} browser(s) simultaneously:")
    for i, user in enumerate(users, 1):
        print(f"     {i}. {user['first_name']} {user['last_name']} ({user['email']})")
    print()

    if len(users) == 1:
        run_bot_for_user(users[0])
    else:
        processes = []
        for user in users:
            process = multiprocessing.Process(target=run_bot_for_user, args=(user,))
            processes.append(process)
            process.start()

        try:
            for process in processes:
                process.join()
        except KeyboardInterrupt:
            print("\n  Stopping all bots...")
            for process in processes:
                process.terminate()
            for process in processes:
                process.join(timeout=5)
            print("  All bots stopped.")


if __name__ == "__main__":
    main()
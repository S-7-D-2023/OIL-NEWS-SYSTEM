# twitter_monitor.py
import os
import time
import logging
import threading
import asyncio
import random
from twikit import Client

class ServerUnavailableError(Exception):
    """X returned 503 — upstream unavailable."""
    pass


class TwitterMonitor:
    def __init__(self, target_user, auth_token, ct0, poll_interval=20):
        self.target_user = target_user
        self.auth_token = auth_token
        self.ct0 = ct0
        self.poll_interval = poll_interval
        self.last_tweet_id = None
        self.running = False
        self.poll_thread = None
        self.watchdog_thread = None
        self.callback = None
        self.client = None
        self.loop = None

        # Error handling
        self._consecutive_errors = 0
        self._consecutive_503s = 0
        self._circuit_open_until = 0.0
        self._max_errors_before_circuit = 5
        self._circuit_cooldown = 300

        # Watchdog state
        self._last_poll_at = 0.0
        self._poll_count = 0

        # Log any uncaught exception from ANY daemon thread
        threading.excepthook = self._thread_excepthook

    # ---------- EXCEPTHOOK ----------
    def _thread_excepthook(self, args):
        logging.critical(
            f"[TWITTER] UNCAUGHT EXCEPTION in thread "
            f"{args.thread.name if args.thread else '?'}: "
            f"{args.exc_type.__name__}: {args.exc_value}"
        )

    # ---------- CLIENT WITH FALLBACK (LAYER 2) ----------
    def init_client(self):
        # First attempt: generic "chrome" impersonation (not pinned to a stale version)
        try:
            self.client = Client('en-US', impersonate='chrome')
            logging.info("[TWITTER] Client initialized with impersonate='chrome'")
        except Exception as e:
            logging.warning(f"[TWITTER] Impersonation failed ({e}) — falling back to default client")
            try:
                self.client = Client('en-US')
                logging.info("[TWITTER] Client initialized WITHOUT impersonation")
            except Exception as e2:
                logging.error(f"[TWITTER] Failed to init any client: {e2}")
                return False

        try:
            self.client.set_cookies({
                'auth_token': self.auth_token,
                'ct0': self.ct0
            })
            # Force Connection: close to avoid upstream resets
            try:
                self.client.http.headers['Connection'] = 'close'
            except Exception:
                pass
            return True
        except Exception as e:
            logging.error(f"[TWITTER] Failed to set cookies: {e}")
            return False

    # ---------- ASYNC FETCH WITH TIMEOUT ----------
    async def _async_fetch_tweets(self):
        try:
            user = await asyncio.wait_for(
                self.client.get_user_by_screen_name(self.target_user),
                timeout=15.0
            )
            if user is None:
                logging.warning(f"[TWITTER] User @{self.target_user} not found")
                return []
            tweets = await asyncio.wait_for(
                self.client.get_user_tweets(user.id, 'Tweets'),
                timeout=15.0
            )
            return tweets or []
        except asyncio.TimeoutError:
            raise ServerUnavailableError("twikit call timed out after 15s") from None
        except Exception as e:
            err = str(e).lower()
            if '503' in err or 'servererror' in err or 'upstream' in err:
                raise ServerUnavailableError(str(e)) from e
            raise

    def _fetch_tweets_sync(self):
        if self.loop is None or self.loop.is_closed():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
        return self.loop.run_until_complete(self._async_fetch_tweets())

    # ---------- START ----------
    def start(self, callback):
        if not self.target_user or not self.auth_token or not self.ct0:
            logging.error("[TWITTER] Missing credentials")
            return False
        if not self.init_client():
            return False

        self.callback = callback
        self.running = True

        self.poll_thread = threading.Thread(
            target=self._poll_loop,
            name="twitter-poll",
            daemon=True
        )
        self.poll_thread.start()

        self.watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="twitter-watchdog",
            daemon=True
        )
        self.watchdog_thread.start()

        logging.info(f"[TWITTER] Started — polling @{self.target_user} every {self.poll_interval}s")
        logging.info("[TWITTER] Watchdog active — dead poll thread will be restarted automatically")
        return True

    # ---------- WATCHDOG (LAYER 3) ----------
    def _watchdog_loop(self):
        while self.running:
            time.sleep(30)
            if not self.running:
                break

            now = time.time()
            stale_after = (self.poll_interval * 3) + 30

            poll_alive = self.poll_thread is not None and self.poll_thread.is_alive()
            poll_fresh = (now - self._last_poll_at) < stale_after

            if not poll_alive:
                logging.critical("[WATCHDOG] Poll thread is DEAD — restarting.")
                self._restart_poll_thread()
            elif not poll_fresh:
                logging.critical(
                    f"[WATCHDOG] Poll thread alive but STALE — no poll for {int(now - self._last_poll_at)}s. "
                    f"Force-restarting."
                )
                self._restart_poll_thread()

    def _restart_poll_thread(self):
        try:
            self.poll_thread = threading.Thread(
                target=self._poll_loop,
                name=f"twitter-poll-{int(time.time())}",
                daemon=True
            )
            self._last_poll_at = time.time()
            self.poll_thread.start()
            logging.info("[WATCHDOG] New poll thread started.")
        except Exception as e:
            logging.critical(f"[WATCHDOG] Failed to restart poll thread: {e}")

    # ---------- POLL LOOP (YOUR ORIGINAL, WITH THE BUG FIXED) ----------
    def _poll_loop(self):
        while self.running:
            try:
                self._last_poll_at = time.time()
                self._poll_count += 1
                if self._poll_count % 10 == 1:
                    logging.info(f"[TWITTER] Heartbeat — poll #{self._poll_count}")

                if time.time() < self._circuit_open_until:
                    remaining = int(self._circuit_open_until - time.time())
                    logging.warning(f"[TWITTER] Circuit open — sleeping {remaining}s")
                    time.sleep(min(remaining, 60))
                    continue

                tweets = self._fetch_tweets_sync()

                # SUCCESS resets both counters
                self._consecutive_errors = 0
                self._consecutive_503s = 0
                self._last_poll_at = time.time()

                if tweets:
                    latest = tweets[0]
                    tweet_id = latest.id
                    if str(tweet_id) != str(self.last_tweet_id):
                        logging.info(f"[TWITTER] NEW TWEET: {latest.text[:100]}...")
                        if self.callback:
                            self.callback({
                                'id': tweet_id,
                                'text': latest.text,
                                'created_at': latest.created_at,
                                'link': f"https://x.com/{self.target_user}/status/{tweet_id}"
                            })
                        self.last_tweet_id = tweet_id
                else:
                    logging.debug("[TWITTER] No new tweet (empty poll — not an error)")

            except ServerUnavailableError as e:
                self._consecutive_errors += 1
                self._consecutive_503s += 1
                logging.warning(
                    f"[TWITTER] 503 upstream ({self._consecutive_503s}/{self._max_errors_before_circuit}): {e}"
                )
                if self._consecutive_503s >= self._max_errors_before_circuit:
                    self._circuit_open_until = time.time() + self._circuit_cooldown
                    logging.error(
                        f"[TWITTER] Circuit OPEN for {self._circuit_cooldown}s after "
                        f"{self._max_errors_before_circuit} consecutive 503s"
                    )
                    self._consecutive_503s = 0
                else:
                    backoff = min(self.poll_interval * (2 ** self._consecutive_503s), 30)
                    time.sleep(backoff + random.uniform(0, 3))

            except Exception as e:
                self._consecutive_errors += 1
                logging.warning(
                    f"[TWITTER] Error ({self._consecutive_errors}): {type(e).__name__}: {e}"
                )
                time.sleep(min(self.poll_interval * 2, 60))

            finally:
                time.sleep(self.poll_interval)

    # ---------- STOP ----------
    def stop(self):
        self.running = False
        if self.poll_thread:
            self.poll_thread.join(timeout=5)
        if self.loop and not self.loop.is_closed():
            self.loop.close()

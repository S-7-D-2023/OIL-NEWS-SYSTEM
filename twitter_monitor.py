# twitter_monitor.py
import os
import time
import logging
import threading
import asyncio
import random
from twikit import Client

class TwitterMonitor:
    def __init__(self, target_user, auth_token, ct0, poll_interval=20):
        self.target_user = target_user
        self.auth_token = auth_token
        self.ct0 = ct0
        self.poll_interval = poll_interval
        self.last_tweet_id = None
        self.running = False
        self.thread = None
        self.callback = None
        self.client = None
        self.loop = None

        # --- Error handling state ---
        self._consecutive_errors = 0        # only REAL errors, not empty polls
        self._consecutive_503s = 0           # specifically upstream failures
        self._circuit_open_until = 0.0       # epoch seconds
        self._max_errors_before_circuit = 5
        self._circuit_cooldown = 300         # 5 minutes

    def init_client(self):
        try:
            self.client = Client('en-US', impersonate='chrome124')
            self.client.set_cookies({
                'auth_token': self.auth_token,
                'ct0': self.ct0
            })
            # Fix for upstream resets: force Connection: close
            try:
                self.client.http.headers['Connection'] = 'close'
            except Exception:
                pass
            logging.info(f"[TWITTER] Client initialized for @{self.target_user}")
            return True
        except Exception as e:
            logging.error(f"[TWITTER] Failed to init client: {e}")
            return False

    async def _async_fetch_tweets(self):
        try:
            user = await self.client.get_user_by_screen_name(self.target_user)
            if user is None:
                logging.warning(f"[TWITTER] User @{self.target_user} not found")
                return []
            tweets = await self.client.get_user_tweets(user.id, 'Tweets')
            return tweets or []
        except Exception as e:
            # Classify the exception
            err_str = str(e).lower()
            if '503' in err_str or 'servererror' in err_str or 'upstream' in err_str:
                raise ServerUnavailableError(str(e)) from e
            raise

    def _fetch_tweets_sync(self):
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
        return self.loop.run_until_complete(self._async_fetch_tweets())

    def start(self, callback):
        if not self.target_user or not self.auth_token or not self.ct0:
            logging.error("[TWITTER] Missing credentials")
            return False
        if not self.init_client():
            return False
        self.callback = callback
        self.running = True
        self.thread = threading.Thread(target=self._poll_loop, daemon=True)
        self.thread.start()
        logging.info(f"[TWITTER] Started — polling @{self.target_user} every {self.poll_interval}s")
        return True

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=5)
        if self.loop:
            self.loop.close()

    def _poll_loop(self):
        while self.running:
            # --- Circuit breaker check ---
            if time.time() < self._circuit_open_until:
                remaining = int(self._circuit_open_until - time.time())
                logging.warning(f"[TWITTER] Circuit open — sleeping {remaining}s")
                time.sleep(min(remaining, 60))
                continue

            try:
                tweets = self._fetch_tweets_sync()

                # SUCCESS: reset all error counters
                self._consecutive_errors = 0
                self._consecutive_503s = 0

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
                # 503: increment both counters, open circuit if threshold reached
                self._consecutive_errors += 1
                self._consecutive_503s += 1
                logging.warning(f"[TWITTER] 503 upstream error ({self._consecutive_503s}/{self._max_errors_before_circuit}): {e}")

                if self._consecutive_503s >= self._max_errors_before_circuit:
                    self._circuit_open_until = time.time() + self._circuit_cooldown
                    logging.error(f"[TWITTER] Circuit OPEN for {self._circuit_cooldown}s after {self._max_errors_before_circuit} consecutive 503s")
                    self._consecutive_503s = 0
                else:
                    # Exponential backoff but capped at 30 s
                    backoff = min(self.poll_interval * (2 ** self._consecutive_503s), 30)
                    jitter = random.uniform(0, 3)
                    time.sleep(backoff + jitter)

            except Exception as e:
                # Non-503 error: count, but do not open circuit as aggressively
                self._consecutive_errors += 1
                logging.warning(f"[TWITTER] Error ({self._consecutive_errors}): {e}")
                time.sleep(min(self.poll_interval * 2, 60))

            finally:
                time.sleep(self.poll_interval)


class ServerUnavailableError(Exception):
    """X returned 503 — upstream unavailable."""
    pass

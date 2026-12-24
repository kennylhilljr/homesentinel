-- The Alexa integration was removed and nothing reads its saved credentials.
-- Device tables and the friendly names already copied onto devices are kept.
DELETE FROM app_settings
WHERE key IN ('alexa_credentials', 'alexa_tokens', 'alexa_cookies', 'alexa_oauth_config');

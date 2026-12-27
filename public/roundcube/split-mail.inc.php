<?php
$config['session_storage'] = 'php';          // files in /tmp, which is memory only (see compose.yaml)
$config['imap_force_lsub'] = true;           // LSUB still succeeds while the LAN archive is offline; LIST does not
$config['imap_cache'] = null;                // no mail text in the database
$config['messages_cache'] = false;
$config['imap_timeout'] = 15;
$config['use_https'] = true;
$config['proxy_whitelist'] = ['10.98.0.4'];  // Caddy: use the real client address for the login limit
$config['login_rate_limit'] = 5;

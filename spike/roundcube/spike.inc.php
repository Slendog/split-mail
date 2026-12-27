<?php
$config['imap_conn_options'] = ['ssl' => ['verify_peer' => false, 'verify_peer_name' => false]]; // spike only
$config['imap_force_lsub'] = true; // LSUB still succeeds while the LAN archive is offline; LIST does not
$config['imap_timeout'] = 15;

<?php
/**
 * Proteknas Festival 2026 — PHP reverse proxy for Hostinger
 *
 * Upload ke: public_html/festival2026/
 * URL publik: https://proteknas.org/festival2026
 *
 * Backend lewat port 80 (bukan 9090) agar tidak diblokir firewall Hostinger:
 *   http://31.97.221.170/festival2026
 */

declare(strict_types=1);

const BACKEND_BASE = 'http://31.97.221.170/festival2026';
const PUBLIC_PREFIX = '/festival2026';
const PUBLIC_HOST = 'proteknas.org';

@ini_set('memory_limit', '256M');
@ini_set('max_execution_time', '60');
@ini_set('post_max_size', '32M');
@ini_set('upload_max_filesize', '32M');

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$reqUri = $_SERVER['REQUEST_URI'] ?? PUBLIC_PREFIX . '/';

// Path only — jangan ikut query string, atau target jadi
// /admin/export?jenis=...?... (filter rusak, PDF kosong)
$pathOnly = parse_url($reqUri, PHP_URL_PATH);
if (!is_string($pathOnly) || $pathOnly === '') {
    $pathOnly = PUBLIC_PREFIX . '/';
}

$path = '/';
if (str_starts_with($pathOnly, PUBLIC_PREFIX)) {
    $rest = substr($pathOnly, strlen(PUBLIC_PREFIX));
    $path = ($rest === '' || $rest === false) ? '/' : $rest;
} else {
    $path = $_SERVER['PATH_INFO'] ?? '/';
}
if ($path === '') {
    $path = '/';
}

$query = $_SERVER['QUERY_STRING'] ?? '';
$target = rtrim(BACKEND_BASE, '/') . $path;
if ($query !== '') {
    $target .= '?' . $query;
}

$headers = [];
// Paksa Host publik agar redirect Flask tidak ke IP:9090
$headers[] = 'Host: ' . PUBLIC_HOST;
$headers[] = 'X-Forwarded-Proto: https';
$headers[] = 'X-Forwarded-Host: ' . PUBLIC_HOST;
$headers[] = 'X-Forwarded-Port: 443';
$headers[] = 'X-Forwarded-Prefix: ' . PUBLIC_PREFIX;
$headers[] = 'X-Forwarded-For: ' . ($_SERVER['REMOTE_ADDR'] ?? 'unknown');
$headers[] = 'X-Real-IP: ' . ($_SERVER['REMOTE_ADDR'] ?? 'unknown');

$forwardAllow = [
    'Accept',
    'Accept-Language',
    'Content-Type',
    'Cookie',
    'Origin',
    'Referer',
    'User-Agent',
    'X-Requested-With',
];

foreach ($_SERVER as $key => $value) {
    if (strpos($key, 'HTTP_') !== 0) {
        continue;
    }
    $name = str_replace(' ', '-', ucwords(strtolower(str_replace('_', ' ', substr($key, 5)))));
    if ($name === 'Host') {
        continue; // sudah dipaksa ke proteknas.org
    }
    if (in_array($name, $forwardAllow, true) && is_string($value) && $value !== '') {
        if ($name === 'Content-Type' && stripos($value, 'multipart/form-data') !== false) {
            continue;
        }
        $headers[] = $name . ': ' . $value;
    }
}

$body = null;
$contentType = $_SERVER['CONTENT_TYPE'] ?? ($_SERVER['HTTP_CONTENT_TYPE'] ?? '');

if (in_array($method, ['POST', 'PUT', 'PATCH', 'DELETE'], true)) {
    if (stripos($contentType, 'multipart/form-data') !== false) {
        $boundary = '----ProteknasProxy' . bin2hex(random_bytes(8));
        $body = build_multipart_body($_POST, $_FILES, $boundary);
        $headers[] = 'Content-Type: multipart/form-data; boundary=' . $boundary;
    } else {
        $body = file_get_contents('php://input');
        if ($contentType !== '') {
            $headers[] = 'Content-Type: ' . $contentType;
        }
    }
}

$ch = curl_init($target);
curl_setopt_array($ch, [
    CURLOPT_CUSTOMREQUEST => $method,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_HEADER => true,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_CONNECTTIMEOUT => 10,
    CURLOPT_TIMEOUT => 60,
    CURLOPT_HTTPHEADER => $headers,
    CURLOPT_ENCODING => '',
]);

if ($body !== null) {
    curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
}

$response = curl_exec($ch);
if ($response === false) {
    http_response_code(502);
    header('Content-Type: text/html; charset=utf-8');
    echo '<h1>Proxy error</h1>';
    echo '<p>Tidak bisa menghubungi server festival.</p>';
    echo '<pre>' . htmlspecialchars(curl_error($ch)) . '</pre>';
    echo '<p>Target: ' . htmlspecialchars($target) . '</p>';
    exit;
}

$status = curl_getinfo($ch, CURLINFO_HTTP_CODE);
$headerSize = curl_getinfo($ch, CURLINFO_HEADER_SIZE);
curl_close($ch);

$rawHeaders = substr($response, 0, $headerSize);
$rawBody = substr($response, $headerSize);

http_response_code($status);

$hopByHop = [
    'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
    'te', 'trailers', 'transfer-encoding', 'upgrade', 'content-encoding',
    'content-length',
];

foreach (explode("\r\n", $rawHeaders) as $line) {
    if ($line === '' || stripos($line, 'HTTP/') === 0) {
        continue;
    }
    $pos = strpos($line, ':');
    if ($pos === false) {
        continue;
    }
    $name = substr($line, 0, $pos);
    $value = ltrim(substr($line, $pos + 1));
    $lname = strtolower($name);

    if (in_array($lname, $hopByHop, true)) {
        continue;
    }

    if ($lname === 'location') {
        $value = rewrite_location($value);
    }

    header($name . ': ' . $value, false);
}

echo $rawBody;

function build_multipart_body(array $post, array $files, string $boundary): string
{
    $out = '';

    foreach ($post as $name => $value) {
        if (is_array($value)) {
            foreach ($value as $v) {
                $out .= "--{$boundary}\r\n";
                $out .= 'Content-Disposition: form-data; name="' . $name . "\"\r\n\r\n";
                $out .= $v . "\r\n";
            }
        } else {
            $out .= "--{$boundary}\r\n";
            $out .= 'Content-Disposition: form-data; name="' . $name . "\"\r\n\r\n";
            $out .= $value . "\r\n";
        }
    }

    foreach ($files as $name => $file) {
        if (is_array($file['name'] ?? null)) {
            continue;
        }
        if (($file['error'] ?? UPLOAD_ERR_NO_FILE) !== UPLOAD_ERR_OK) {
            continue;
        }
        $filename = $file['name'];
        $tmp = $file['tmp_name'];
        $type = $file['type'] ?: 'application/octet-stream';
        $content = file_get_contents($tmp);
        $out .= "--{$boundary}\r\n";
        $out .= 'Content-Disposition: form-data; name="' . $name . '"; filename="' . str_replace('"', '', $filename) . "\"\r\n";
        $out .= 'Content-Type: ' . $type . "\r\n\r\n";
        $out .= $content . "\r\n";
    }

    $out .= "--{$boundary}--\r\n";
    return $out;
}

function rewrite_location(string $location): string
{
    // Semua bentuk backend → URL publik HTTPS
    $patterns = [
        '#^https?://31\.97\.221\.170:9090#i',
        '#^https?://31\.97\.221\.170#i',
        '#^https?://127\.0\.0\.1:9090#i',
        '#^https?://127\.0\.0\.1#i',
        '#^https?://0\.0\.0\.0:9090#i',
    ];
    foreach ($patterns as $pattern) {
        $location = preg_replace($pattern, 'https://' . PUBLIC_HOST, $location) ?? $location;
    }

    // Path absolut tanpa prefix
    if (isset($location[0]) && $location[0] === '/' && strpos($location, PUBLIC_PREFIX) !== 0) {
        $location = PUBLIC_PREFIX . $location;
    }

    return $location;
}

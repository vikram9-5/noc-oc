/**
 * Zabbix Media Type Script for RCA (Root Cause Analysis) Integration
 *
 * Runs inside Zabbix's embedded JavaScript engine. Sends a webhook request
 * to the RCA service when a new PROBLEM event fires, so it can post a root
 * cause analysis back onto the event (visible in Monitoring > Problems).
 *
 * The Action wired up by scripts/setup_rca_webhook.py only has a "problem"
 * operation (no recovery/update operations), so this script only ever needs
 * to handle the PROBLEM case -- unlike zabbix_mediatype_glpi.js it does not
 * need to branch on recovery/update.
 *
 * PARAMETERS (configured in the Media Type by setup_rca_webhook.py):
 * - webhook_url: URL of the RCA service (http://rca-service:5003/webhook)
 * - event_id: {EVENT.ID}
 * - event_severity: {EVENT.SEVERITY}
 * - trigger_id: {TRIGGER.ID}
 * - trigger_name: {TRIGGER.NAME}
 * - host_id: {HOST.ID}
 * - host_name: {HOST.NAME}
 */

try {
    var params = JSON.parse(value);

    if (!params.webhook_url) {
        throw 'webhook_url parameter is required';
    }

    var payload = {
        event_id: params.event_id || '',
        severity: params.event_severity || '',
        trigger_id: params.trigger_id || '',
        trigger_name: params.trigger_name || '',
        host_id: params.host_id || '',
        host_name: params.host_name || ''
    };

    Zabbix.log(4, '[RCA] Requesting analysis for event ' + payload.event_id +
        ', host: ' + payload.host_name);

    var request = new HttpRequest();
    request.addHeader('Content-Type: application/json');

    var response = request.post(params.webhook_url, JSON.stringify(payload));
    var responseCode = request.getStatus();

    Zabbix.log(4, '[RCA] Response code: ' + responseCode);

    if (responseCode < 200 || responseCode >= 300) {
        throw 'HTTP request failed with code ' + responseCode + ': ' + response;
    }

    var result;
    try {
        result = JSON.parse(response);
    } catch (e) {
        result = { status: 'ok', raw_response: response };
    }

    if (result.status === 'error') {
        throw 'RCA service error: ' + (result.message || 'Unknown error');
    }

    // "Process tags" is on for this media type, so Zabbix parses the return
    // value as JSON -- a bare 'OK' logged a parse error on every alert.
    return JSON.stringify({});

} catch (error) {
    Zabbix.log(3, '[RCA] Error: ' + error);
    throw 'RCA Integration failed: ' + error;
}

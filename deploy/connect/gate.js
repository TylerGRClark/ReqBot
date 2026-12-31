// The connect bundle's tool allow-list (docs/CONNECTING_AI_TOOLS.md). Runs inside nginx (njs).
//
// Only read-only MCP calls get through: a method or a tool that is not on the lists is refused before it reaches ReqBot.
// Methods the server does not offer get the standard JSON-RPC "Method not found" (-32601) answer, NOT a plain HTTP error:
// AI tools first try newer-protocol calls (such as "server/discover") and fall back when told "not found"; some of them
// give up and remember the failure if they are told "forbidden" instead.
// A reply larger than MAX_REPLY is replaced by a plain, readable error (code REPLY_TOO_LARGE) so a client is never handed a half-cut answer.
// MAX_REPLY must stay below connect.conf.template's subrequest_output_buffer_size, or nginx fails first with a bare "Bad Gateway".
var DEFAULT_TOOLS = ['get_status', 'list_documents', 'search_requirements', 'trace_requirement', 'compare_documents', 'map_evidence'];
var ALLOWED_METHODS = ['initialize', 'notifications/initialized', 'ping', 'tools/list', 'tools/call'];
var MAX_REPLY = 12 * 1024 * 1024;   // a whole 2,000-row checklist is about 6 MB; most replies are far smaller

function allowedTools() {
    var env = (typeof process !== 'undefined' && process.env && process.env.REQBOT_CONNECT_TOOLS) || '';
    var list = env.split(',').map(function (t) { return t.trim(); }).filter(function (t) { return t.length > 0; });
    return list.length ? list : DEFAULT_TOOLS;
}

function reply(r, status, id, code, message) {
    r.headersOut['Content-Type'] = 'application/json';
    r.return(status, JSON.stringify({jsonrpc: '2.0', id: id === undefined ? null : id, error: {code: code, message: message}}));
}

// The tool list a client is shown must match what it may call: drop the tools that are switched off. (Null when the reply cannot be read, so that nothing is shown rather than everything.)
function onlyAllowed(text, tools) {
    try {
        var body = JSON.parse(text);
        var items = Array.isArray(body) ? body : [body];
        items.forEach(function (item) {
            if (item && item.result && Array.isArray(item.result.tools)) {
                item.result.tools = item.result.tools.filter(function (t) { return tools.indexOf(t.name) >= 0; });
            }
        });
        return JSON.stringify(body);
    } catch (e) {
        return null;
    }
}

async function gate(r) {
    if (r.method !== 'POST') { r.variables.tool = 'refused:' + r.method; reply(r, 405, null, -32600, 'POST only'); return; }
    var parsed;
    try { parsed = JSON.parse(r.requestText || ''); } catch (e) { r.variables.tool = 'refused:not json'; reply(r, 400, null, -32700, 'not JSON'); return; }
    var msgs = Array.isArray(parsed) ? parsed : [parsed];
    var tools = allowedTools();
    var called = [];
    var listing = false;
    for (var i = 0; i < msgs.length; i++) {
        var m = msgs[i];
        if (!m || typeof m.method !== 'string' || ALLOWED_METHODS.indexOf(m.method) < 0) {
            r.variables.tool = 'method:' + String(m && m.method).slice(0, 40);
            reply(r, 200, m && m.id, -32601, 'Method not found');
            return;
        }
        if (m.method === 'tools/list') { listing = true; }
        if (m.method === 'tools/call') {
            var name = m.params && m.params.name;
            if (tools.indexOf(name) < 0) {
                r.variables.tool = 'refused:tool ' + String(name).slice(0, 40);
                reply(r, 403, m.id, -32600, 'tool not allowed');
                return;
            }
            called.push(name);
        }
    }
    r.variables.tool = called.length ? called.join(',') : 'protocol';
    // Send on what was checked, never the caller's own text: a body with a key written twice could otherwise be read one way here and another by ReqBot.
    var rep = await r.subrequest('/_inner', {method: 'POST', body: JSON.stringify(parsed)});
    var buf = rep.responseBuffer;
    if (buf && buf.length > MAX_REPLY) {
        r.variables.tool = r.variables.tool + ' (too large)';
        if (msgs.length === 1 && msgs[0].method === 'tools/call') {
            // an answer the assistant can read and act on (a tool error result), not a transport failure it can only call "Bad Gateway"
            r.headersOut['Content-Type'] = 'application/json';
            r.return(200, JSON.stringify({jsonrpc: '2.0', id: msgs[0].id === undefined ? null : msgs[0].id, result: {isError: true, content: [{type: 'text', text: '[REPLY_TOO_LARGE] This answer is larger than this connection allows (' + Math.round(MAX_REPLY / 1048576) + ' MB). Ask for less: for a checklist, pass a section (for example section "2.4"); for a search, lower the number of results or name one document.'}]}}));
            return;
        }
        reply(r, 502, msgs[0] && msgs[0].id, -32603, 'REPLY_TOO_LARGE: reply too large for this connection');
        return;
    }
    r.headersOut['Content-Type'] = rep.headersOut['Content-Type'] || 'application/json';
    if (!listing || !buf) { r.return(rep.status, buf); return; }
    var shown = onlyAllowed(buf.toString(), tools);
    if (shown === null) { reply(r, 502, msgs[0].id, -32603, 'the tool list could not be read'); return; }
    r.return(rep.status, shown);
}
export default {gate};

const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => HTML_ESCAPES[ch]);
}

class PropTradeDashboard {
    constructor() {
        const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
        this.wsUrl = `${scheme}://${location.host}/ws/dashboard`;
        this.ws = null;
        this.elements = {
            connectionStatus: document.getElementById('connectionStatus'),
            vpsOnline: document.getElementById('vpsOnline'),
            activeSignals: document.getElementById('activeSignals'),
            propProfit: document.getElementById('propProfit'),
            brokerProfit: document.getElementById('brokerProfit'),
            netProfit: document.getElementById('netProfit'),
            vpsBadge: document.getElementById('vpsBadge'),
            vpsGrid: document.getElementById('vpsGrid'),
            positionsBadge: document.getElementById('positionsBadge'),
            positionsBody: document.getElementById('positionsBody'),
            lastUpdate: document.getElementById('lastUpdate'),
            notifications: document.getElementById('notifications')
        };
        this.emptyVpsHtml = this.elements.vpsGrid.innerHTML;
        this.emptyPositionsHtml = this.elements.positionsBody.innerHTML;
        this.infoIconHtml = this.elements.positionsBody.querySelector('svg').outerHTML;
        this.connect();
    }

    connect() {
        this.ws = new WebSocket(this.wsUrl);
        this.ws.onopen = () => this.setConnected(true);
        this.ws.onclose = () => {
            this.setConnected(false);
            setTimeout(() => this.connect(), 5000);
        };
        this.ws.onmessage = (e) => {
            const msg = JSON.parse(e.data);
            if (msg.type === 'init' || msg.type === 'update') {
                this.update(msg.data);
            } else if (msg.type === 'trade_event') {
                this.notify(msg.data || {});
            }
        };
    }

    setConnected(connected) {
        const dot = this.elements.connectionStatus.querySelector('.status-dot');
        const text = this.elements.connectionStatus.querySelector('span:last-child');
        dot.className = 'status-dot ' + (connected ? 'online' : 'offline');
        text.textContent = connected ? 'Connected' : 'Disconnected';
    }

    update(data) {
        if (data.summary) this.updateSummary(data.summary);
        if (data.vps_list) {
            this.updateVPS(data.vps_list);
            this.updatePositions(data.vps_list);
        }
        this.elements.lastUpdate.textContent = new Date().toLocaleTimeString();
    }

    updateSummary(summary) {
        this.elements.vpsOnline.textContent = `${summary.vps_online}/${summary.vps_total}`;
        this.elements.activeSignals.textContent = summary.active_signals;
        this.setProfit(this.elements.propProfit, summary.total_prop_profit);
        this.setProfit(this.elements.brokerProfit, summary.total_broker_profit);
        this.setProfit(this.elements.netProfit, summary.net_profit);
    }

    setProfit(element, value) {
        element.textContent = this.fmtProfit(value);
        element.className = 'card-value ' + this.plClass(value);
    }

    updateVPS(list) {
        const online = list.filter(vps => vps.online).length;
        this.elements.vpsBadge.textContent = `${online} online`;

        this.elements.vpsGrid.innerHTML = list.length
            ? list.map(vps => this.vpsCard(vps)).join('')
            : this.emptyVpsHtml;
    }

    vpsCard(vps) {
        const net = (Number(vps.total_prop_profit) || 0) + (Number(vps.total_broker_profit) || 0);
        const pairs = vps.pairs || [];
        const pairsHtml = pairs.length
            ? pairs.map(pair => this.pairRow(pair)).join('')
            : `<div class="empty-state-inline">${this.infoIconHtml}<span>No pairs reported</span></div>`;

        return `
            <div class="vps-card${vps.online ? '' : ' offline'}">
                <div class="vps-header">
                    <span class="vps-name">${escapeHtml(vps.vps_id)}</span>
                    <span class="vps-status ${vps.online ? 'online' : 'offline'}">${vps.online ? 'Online' : 'Offline'}</span>
                </div>
                <div class="vps-pairs">${pairsHtml}</div>
                <div class="vps-footer">
                    <span>Net</span>
                    <span class="pair-profit ${this.plClass(net)}">${escapeHtml(this.fmtProfit(net))}</span>
                </div>
            </div>
        `;
    }

    pairRow(pair) {
        const prop = pair.prop || {};
        const broker = pair.broker || {};
        return `
            <div class="pair-row">
                <div class="pair-info">
                    <span class="pair-id">${escapeHtml(pair.pair_id)}</span>
                    ${this.pairAccount('P', prop)}
                    ${this.pairAccount('B', broker)}
                </div>
                <div class="pair-profits">
                    <span class="pair-profit ${this.plClass(prop.profit)}">${escapeHtml(this.fmtProfit(prop.profit))}</span>
                    <span class="pair-profit ${this.plClass(broker.profit)}">${escapeHtml(this.fmtProfit(broker.profit))}</span>
                </div>
            </div>
        `;
    }

    pairAccount(label, account) {
        const symbol = account.actual_symbol || account.symbol || '';
        return `<span class="pair-account">${label}: ${escapeHtml(account.login ?? '-')} <span class="pair-symbol">${escapeHtml(symbol)}</span></span>`;
    }

    updatePositions(vpsList) {
        const rows = [];
        vpsList.forEach(vps => {
            (vps.pairs || []).forEach(pair => {
                (pair.prop?.positions || []).forEach(pos => {
                    rows.push(this.positionRow(vps.vps_id, pair.pair_id, 'prop', pair.prop.login, pos));
                });
                (pair.broker?.positions || []).forEach(pos => {
                    rows.push(this.positionRow(vps.vps_id, pair.pair_id, 'broker', pair.broker.login, pos));
                });
            });
        });

        this.elements.positionsBadge.textContent = `${rows.length} ${rows.length === 1 ? 'position' : 'positions'}`;
        this.elements.positionsBody.innerHTML = rows.length ? rows.join('') : this.emptyPositionsHtml;
    }

    positionRow(vpsId, pairId, accountType, login, position) {
        const isLong = position.type === 'long';
        return `
            <tr>
                <td>${escapeHtml(vpsId)}</td>
                <td>${escapeHtml(pairId)}</td>
                <td>${escapeHtml(login)}</td>
                <td><span class="account-type ${accountType}">${accountType}</span></td>
                <td>${escapeHtml(position.symbol)}</td>
                <td class="${isLong ? 'direction-long' : 'direction-short'}">${isLong ? 'LONG' : 'SHORT'}</td>
                <td>${escapeHtml(this.fmtVolume(position.volume))}</td>
                <td>${escapeHtml(this.fmtPrice(position.open_price))}</td>
                <td>${escapeHtml(this.fmtPrice(position.current_price))}</td>
                <td class="profit-cell ${this.plClass(position.profit)}">${escapeHtml(this.fmtProfit(position.profit))}</td>
            </tr>
        `;
    }

    plClass(value) {
        return (Number(value) || 0) >= 0 ? 'positive' : 'negative';
    }

    fmtProfit(value) {
        const v = Number(value) || 0;
        return (v < 0 ? '-' : '+') + '$' + Math.abs(v).toFixed(2);
    }

    fmtPrice(value) {
        const v = Number(value);
        if (!v) return '-';
        return v > 100 ? v.toFixed(2) : v.toFixed(5);
    }

    fmtVolume(value) {
        return (Number(value) || 0).toFixed(2);
    }

    notify(data) {
        const stack = this.elements.notifications;
        const note = document.createElement('div');
        note.className = 'trade-notification';
        note.textContent = this.tradeText(data);
        stack.appendChild(note);
        while (stack.children.length > 5) {
            stack.firstElementChild.remove();
        }
        setTimeout(() => note.remove(), 5000);
    }

    tradeText(data) {
        const action = String(data.action || 'trade').toUpperCase();
        const ticket = `#${data.master_ticket ?? '-'}`;
        switch (data.action) {
            case 'open':
                return `${action} ${data.direction} ${this.fmtVolume(data.volume)} ${data.symbol} ${ticket}`;
            case 'modify':
                return `${action} ${data.symbol} ${ticket} TP ${this.fmtPrice(data.tp)} SL ${this.fmtPrice(data.sl)}`;
            default:
                return `${action} ${ticket}`;
        }
    }
}

document.addEventListener('DOMContentLoaded', () => new PropTradeDashboard());

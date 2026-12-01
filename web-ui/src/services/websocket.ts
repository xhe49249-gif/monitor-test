type WebSocketEventHandler = (data: any) => void;

class WebSocketService {
  private ws: WebSocket | null = null;
  private reconnectInterval = 3000;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private listeners: Map<string, WebSocketEventHandler[]> = new Map();
  public isConnected = false;
  private shouldConnect = false;

  public start() {
    this.shouldConnect = true;
    if (!this.ws && this.reconnectTimer === null) {
      this.connect();
    }
  }

  public stop() {
    this.shouldConnect = false;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const socket = this.ws;
    this.ws = null;
    socket?.close();
    this.markDisconnected();
  }

  private markDisconnected() {
    if (this.isConnected) {
      this.isConnected = false;
      this.emit('disconnected', { isConnected: false });
    }
  }

  private scheduleReconnect() {
    if (!this.shouldConnect || this.reconnectTimer !== null) {
      return;
    }
    const reconnectTimer = setTimeout(async () => {
      let expired = false;
      try {
        const response = await fetch('/auth/status', { credentials: 'same-origin', cache: 'no-store' });
        expired = response.status === 401;
      } catch {
        // The socket connection below will retry if the server is still offline.
      }
      if (this.reconnectTimer !== reconnectTimer) {
        return;
      }
      this.reconnectTimer = null;
      if (expired) {
        this.emit('session_expired', {});
        return;
      }
      if (this.shouldConnect && !this.ws) {
        this.connect();
      }
    }, this.reconnectInterval);
    this.reconnectTimer = reconnectTimer;
  }

  private connect() {
    // Determine the protocol (ws or wss) based on the current page protocol
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = window.location.host; // This includes port if present

    const url = `${protocol}//${host}/ws`;

    const socket = new WebSocket(url);
    this.ws = socket;

    socket.onopen = () => {
      if (this.ws !== socket) {
        return;
      }
      this.isConnected = true;
      this.emit('connected', { isConnected: true });
    };

    socket.onmessage = (event) => {
      if (this.ws !== socket) {
        return;
      }
      try {
        const message = JSON.parse(event.data);
        // Expecting message format: { type: 'event_type', data: ... }
        if (message.type) {
          this.emit(message.type, message.data);
        }
      } catch (e) {
        console.error('Failed to parse WebSocket message', e);
      }
    };

    socket.onclose = (event) => {
      if (this.ws !== socket) {
        return;
      }
      this.ws = null;
      this.markDisconnected();
      if (event.code === 1008) {
        this.emit('session_expired', {});
        return;
      }
      this.scheduleReconnect();
    };

    socket.onerror = () => {
      socket.close();
    };
  }

  public on(event: string, handler: WebSocketEventHandler) {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, []);
    }
    this.listeners.get(event)?.push(handler);
  }

  public off(event: string, handler: WebSocketEventHandler) {
    const handlers = this.listeners.get(event);
    if (handlers) {
      const index = handlers.indexOf(handler);
      if (index !== -1) {
        handlers.splice(index, 1);
      }
    }
  }

  private emit(event: string, data: any) {
    const handlers = this.listeners.get(event);
    if (handlers) {
      handlers.forEach((handler) => handler(data));
    }
  }
}

// Export a singleton instance
export const wsService = new WebSocketService();

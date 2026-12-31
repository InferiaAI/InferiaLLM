package control

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"nhooyr.io/websocket"
)

// A transport connection and the worker's own Hello are both insufficient.
// The control plane has to acknowledge every new connection.
func TestReadinessAcrossReconnect(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	connections := make(chan *websocket.Conn)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer conn.CloseNow()
		if _, _, err := conn.Read(ctx); err != nil {
			return
		}
		select {
		case connections <- conn:
		case <-ctx.Done():
			return
		}
		for {
			if _, _, err := conn.Read(ctx); err != nil {
				return
			}
		}
	}))
	defer server.Close()
	defer cancel()

	ch := &Channel{
		ChannelURL: wsURL(server.URL),
		Token:      func() string { return "test" },
		Dispatcher: newFakeDispatcher(),
	}
	if ch.IsReady() {
		t.Fatal("ready before initial connection")
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		_ = ch.Run(ctx)
	}()
	waitReady := func(want bool) {
		t.Helper()
		for ch.IsReady() != want {
			select {
			case <-ctx.Done():
				t.Fatalf("readiness never reached %t", want)
			case <-time.After(time.Millisecond):
			}
		}
	}
	for attempt := 0; attempt < 2; attempt++ {
		var conn *websocket.Conn
		select {
		case conn = <-connections:
		case <-ctx.Done():
			t.Fatalf("expected connection %d", attempt+1)
		}
		if ch.IsReady() {
			t.Fatalf("ready before control-plane Hello on connection %d", attempt+1)
		}
		if err := writeJSON(ctx, conn, Envelope{Type: MsgHello, Body: HelloBody{ChannelID: "active"}}); err != nil {
			t.Fatal(err)
		}
		waitReady(true)
		if attempt == 0 {
			_ = conn.CloseNow()
			waitReady(false)
		}
	}
	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("channel did not stop")
	}
	if ch.IsReady() {
		t.Fatal("ready after shutdown")
	}
}

func TestMalformedHelloCannotMakeChannelReady(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer conn.CloseNow()
		_ = writeJSON(r.Context(), conn, Envelope{Type: MsgHello, Body: HelloBody{}})
		for {
			if _, _, err := conn.Read(r.Context()); err != nil {
				return
			}
		}
	}))
	defer server.Close()
	ch := &Channel{ChannelURL: wsURL(server.URL), Token: func() string { return "test" }}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	err := ch.connectOnce(ctx)
	if err == nil || ctx.Err() != nil || ch.IsReady() {
		t.Fatalf("malformed handshake should close promptly, got err=%v ready=%t", err, ch.IsReady())
	}
}

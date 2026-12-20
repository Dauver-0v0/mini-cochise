// Mini Cochise session egress proxy.
//
// The proxy runs on an internal Docker network shared only with the session's
// attacker container.  It is also attached to the normal attacker network so
// it can reach the authorised target.  Only hosts listed in ALLOW_JSON are
// reachable; every other CONNECT / HTTP request gets 403.
package main

import (
	"encoding/json"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strings"
	"time"
)

type Policy struct {
	Entries []string `json:"entries"`
}

func main() {
	raw := os.Getenv("ALLOW_JSON")
	policy := Policy{}
	if strings.TrimSpace(raw) != "" {
		if err := json.Unmarshal([]byte(raw), &policy); err != nil {
			log.Fatalf("bad ALLOW_JSON: %v", err)
		}
	}
	allow := map[string]bool{}
	for _, entry := range policy.Entries {
		value := strings.ToLower(strings.TrimSpace(entry))
		if value != "" {
			allow[value] = true
		}
	}
	allowed := func(host, port string) bool {
		host = strings.ToLower(strings.Trim(host, "[]"))
		if host == "" || port == "" {
			return false
		}
		return allow[host+":"+port] || allow[host]
	}

	transport := &http.Transport{
		Proxy:                 nil, // never chain through another proxy
		DialContext:           (&net.Dialer{Timeout: 10 * time.Second}).DialContext,
		ResponseHeaderTimeout: 15 * time.Second,
	}

	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodConnect {
			host, port, err := net.SplitHostPort(r.Host)
			if err != nil {
				http.Error(w, "bad target", http.StatusBadRequest)
				return
			}
			if !allowed(host, port) {
				log.Printf("DENY CONNECT %s:%s", host, port)
				http.Error(w, "target not in session scope", http.StatusForbidden)
				return
			}
			dest, err := net.DialTimeout("tcp", net.JoinHostPort(host, port), 10*time.Second)
			if err != nil {
				log.Printf("DIAL FAIL %s:%s: %v", host, port, err)
				http.Error(w, "target unreachable", http.StatusBadGateway)
				return
			}
			hijacker, ok := w.(http.Hijacker)
			if !ok {
				dest.Close()
				http.Error(w, "hijack unsupported", http.StatusInternalServerError)
				return
			}
			client, _, err := hijacker.Hijack()
			if err != nil {
				dest.Close()
				return
			}
			log.Printf("ALLOW CONNECT %s:%s", host, port)
			_, _ = client.Write([]byte("HTTP/1.1 200 Connection Established\r\n\r\n"))
			go func() {
				_, _ = io.Copy(dest, client)
				_ = dest.Close()
			}()
			go func() {
				_, _ = io.Copy(client, dest)
				_ = client.Close()
			}()
			return
		}

		host := r.URL.Hostname()
		port := r.URL.Port()
		if port == "" {
			if r.URL.Scheme == "https" {
				port = "443"
			} else {
				port = "80"
			}
		}
		if !allowed(host, port) {
			log.Printf("DENY %s %s:%s", r.Method, host, port)
			http.Error(w, "target not in session scope", http.StatusForbidden)
			return
		}
		log.Printf("ALLOW %s %s:%s", r.Method, host, port)
		outbound := r.Clone(r.Context())
		outbound.RequestURI = ""
		outbound.Header.Del("Proxy-Connection")
		outbound.Header.Del("Proxy-Authorization")
		resp, err := (&http.Client{Transport: transport, Timeout: 30 * time.Second}).Do(outbound)
		if err != nil {
			http.Error(w, "target unreachable", http.StatusBadGateway)
			return
		}
		defer resp.Body.Close()
		for key, values := range resp.Header {
			for _, value := range values {
				w.Header().Add(key, value)
			}
		}
		w.WriteHeader(resp.StatusCode)
		_, _ = io.Copy(w, resp.Body)
	})

	server := &http.Server{
		Addr:              ":3128",
		Handler:           handler,
		ReadHeaderTimeout: 15 * time.Second,
	}
	log.Printf("egress proxy listening :3128 allow=%v", policy.Entries)
	log.Fatal(server.ListenAndServe())
}

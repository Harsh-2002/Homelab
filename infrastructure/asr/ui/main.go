package main

import (
	"bufio"
	"context"
	"embed"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"log"
	"math"
	"mime/multipart"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

//go:embed static
var embedded embed.FS

var contentTypes = map[string]string{
	".html":  "text/html; charset=utf-8",
	".css":   "text/css; charset=utf-8",
	".js":    "text/javascript; charset=utf-8",
	".json":  "application/json; charset=utf-8",
	".svg":   "image/svg+xml",
	".png":   "image/png",
	".woff2": "font/woff2",
	".txt":   "text/plain; charset=utf-8",
}

var allowedExtensions = map[string]bool{
	".webm": true,
	".m4a":  true,
	".mp4":  true,
	".mp3":  true,
	".wav":  true,
	".ogg":  true,
	".flac": true,
}

var allowedLanguages = map[string]bool{
	"en": true, "fr": true, "de": true, "it": true, "es": true, "pt": true,
	"el": true, "nl": true, "pl": true, "zh": true, "ja": true, "ko": true,
	"vi": true, "ar": true,
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(status int) {
	w.status = status
	w.ResponseWriter.WriteHeader(status)
}

func (w *statusWriter) Write(body []byte) (int, error) {
	if w.status == 0 {
		w.status = http.StatusOK
	}
	return w.ResponseWriter.Write(body)
}

func env(key, fallback string) string {
	if value := strings.TrimSpace(os.Getenv(key)); value != "" {
		return value
	}
	return fallback
}

func port() string {
	return env("PORT", "3000")
}

func maxUploadBytes() int64 {
	mb, err := strconv.Atoi(env("MAX_UPLOAD_MB", "70"))
	if err != nil || mb < 1 {
		mb = 70
	}
	return int64(mb) << 20
}

func envInt(key string, fallback, minimum int) int {
	value, err := strconv.Atoi(strings.TrimSpace(os.Getenv(key)))
	if err != nil || value < minimum {
		return fallback
	}
	return value
}

func maxAudioSeconds() int {
	return envInt("MAX_AUDIO_SECONDS", 600, 1)
}

func globalRequestsPerHour() int {
	return envInt("GLOBAL_REQUESTS_PER_HOUR", 60, 1)
}

func ffprobeNumber(path string, args ...string) (float64, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, "ffprobe", args...)
	command.Stderr = io.Discard
	output, err := command.Output()
	if err != nil {
		return 0, err
	}
	value, err := strconv.ParseFloat(strings.TrimSpace(string(output)), 64)
	if err != nil || math.IsNaN(value) || math.IsInf(value, 0) || value <= 0 {
		return 0, errors.New("invalid audio duration")
	}
	return value, nil
}

func probePacketEnd(path string) (float64, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, "ffprobe",
		"-v", "error",
		"-select_streams", "a:0",
		"-show_entries", "packet=pts_time,duration_time",
		"-of", "csv=p=0",
		path,
	)
	command.Stderr = io.Discard
	stdout, err := command.StdoutPipe()
	if err != nil {
		return 0, err
	}
	if err := command.Start(); err != nil {
		return 0, err
	}
	end := 0.0
	scanner := bufio.NewScanner(stdout)
	for scanner.Scan() {
		fields := strings.Split(scanner.Text(), ",")
		if len(fields) == 0 {
			continue
		}
		pts, err := strconv.ParseFloat(strings.TrimSpace(fields[0]), 64)
		if err != nil {
			continue
		}
		stop := pts
		if len(fields) > 1 {
			if duration, err := strconv.ParseFloat(strings.TrimSpace(fields[1]), 64); err == nil && duration > 0 {
				stop += duration
			}
		}
		if stop > end {
			end = stop
		}
	}
	scanErr := scanner.Err()
	waitErr := command.Wait()
	if waitErr != nil {
		return 0, waitErr
	}
	if scanErr != nil {
		return 0, scanErr
	}
	if math.IsNaN(end) || math.IsInf(end, 0) || end <= 0 {
		return 0, errors.New("no audio packets")
	}
	return end, nil
}

func probeDuration(path string) (float64, error) {
	if duration, err := ffprobeNumber(path,
		"-v", "error",
		"-show_entries", "format=duration",
		"-of", "default=noprint_wrappers=1:nokey=1",
		path,
	); err == nil {
		return duration, nil
	}
	if duration, err := ffprobeNumber(path,
		"-v", "error",
		"-select_streams", "a:0",
		"-show_entries", "stream=duration",
		"-of", "default=noprint_wrappers=1:nokey=1",
		path,
	); err == nil {
		return duration, nil
	}
	return probePacketEnd(path)
}

func securityHeaders(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Security-Policy",
			"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "+
				"font-src 'self'; media-src 'self' blob:; connect-src 'self'; object-src 'none'; "+
				"base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Referrer-Policy", "no-referrer")
		w.Header().Set("Permissions-Policy", "microphone=(self), camera=(), geolocation=(), payment=()")
		w.Header().Set("Cross-Origin-Opener-Policy", "same-origin")
		w.Header().Set("Cross-Origin-Resource-Policy", "same-origin")
		w.Header().Set("X-Robots-Tag", "noindex, nofollow")
		next.ServeHTTP(w, r)
	})
}

func accessLog(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		sw := &statusWriter{ResponseWriter: w}
		next.ServeHTTP(sw, r)
		status := sw.status
		if status == 0 {
			status = http.StatusOK
		}
		log.Printf("%s %s %d %s", r.Method, r.URL.Path, status, time.Since(start).Round(time.Millisecond))
	})
}

func requestHostname(r *http.Request) string {
	host := r.Host
	if parsed, _, err := net.SplitHostPort(host); err == nil {
		host = parsed
	}
	return strings.TrimSuffix(strings.ToLower(host), ".")
}

func requestScheme(r *http.Request) string {
	if r.TLS != nil {
		return "https"
	}
	proto := strings.TrimSpace(strings.Split(r.Header.Get("X-Forwarded-Proto"), ",")[0])
	if strings.EqualFold(proto, "https") {
		return "https"
	}
	return "http"
}

func defaultPort(scheme string) string {
	if scheme == "https" {
		return "443"
	}
	return "80"
}

func requestPort(r *http.Request) string {
	if _, port, err := net.SplitHostPort(r.Host); err == nil {
		return port
	}
	return defaultPort(requestScheme(r))
}

func sameOrigin(r *http.Request) bool {
	if site := r.Header.Get("Sec-Fetch-Site"); site != "" && site != "same-origin" && site != "none" {
		return false
	}
	origin := r.Header.Get("Origin")
	if origin == "" {
		return true
	}
	parsed, err := url.Parse(origin)
	if err != nil || parsed.Host == "" || parsed.Scheme == "null" {
		return false
	}
	scheme := requestScheme(r)
	if parsed.Scheme != scheme {
		return false
	}
	if !strings.EqualFold(strings.TrimSuffix(parsed.Hostname(), "."), requestHostname(r)) {
		return false
	}
	originPort := parsed.Port()
	if originPort == "" {
		originPort = defaultPort(parsed.Scheme)
	}
	return originPort == requestPort(r)
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func clientIP(r *http.Request) string {
	if forwarded := strings.TrimSpace(r.Header.Get("X-Real-IP")); forwarded != "" && net.ParseIP(forwarded) != nil {
		return forwarded
	}
	if host, _, err := net.SplitHostPort(r.RemoteAddr); err == nil {
		return host
	}
	return r.RemoteAddr
}

func acquire(ctx context.Context, slots chan struct{}, wait time.Duration) bool {
	select {
	case slots <- struct{}{}:
		return true
	default:
	}
	timer := time.NewTimer(wait)
	defer timer.Stop()
	select {
	case slots <- struct{}{}:
		return true
	case <-ctx.Done():
		return false
	case <-timer.C:
		return false
	}
}

func release(slots chan struct{}) {
	select {
	case <-slots:
	default:
	}
}

type ipState struct {
	active int
	hits   []time.Time
}

type globalLimiter struct {
	mu    sync.Mutex
	hits  []time.Time
	limit int
}

func (g *globalLimiter) admit(now time.Time) (bool, int) {
	g.mu.Lock()
	defer g.mu.Unlock()
	cutoff := now.Add(-time.Hour)
	kept := g.hits[:0]
	for _, hit := range g.hits {
		if hit.After(cutoff) {
			kept = append(kept, hit)
		}
	}
	g.hits = kept
	if len(g.hits) >= g.limit {
		retry := int(g.hits[0].Add(time.Hour).Sub(now).Seconds()) + 1
		if retry < 1 {
			retry = 1
		}
		return false, retry
	}
	g.hits = append(g.hits, now)
	return true, 0
}

func (g *globalLimiter) current(now time.Time) int {
	g.mu.Lock()
	defer g.mu.Unlock()
	cutoff := now.Add(-time.Hour)
	kept := g.hits[:0]
	for _, hit := range g.hits {
		if hit.After(cutoff) {
			kept = append(kept, hit)
		}
	}
	g.hits = kept
	return len(g.hits)
}

type queueTracker struct {
	mu      sync.Mutex
	waiting []string
	active  string
}

func (q *queueTracker) enqueue(id string) {
	if id == "" {
		return
	}
	q.mu.Lock()
	defer q.mu.Unlock()
	for _, waiting := range q.waiting {
		if waiting == id {
			return
		}
	}
	q.waiting = append(q.waiting, id)
}

func (q *queueTracker) start(id string) {
	if id == "" {
		return
	}
	q.mu.Lock()
	defer q.mu.Unlock()
	for index, waiting := range q.waiting {
		if waiting == id {
			q.waiting = append(q.waiting[:index], q.waiting[index+1:]...)
			break
		}
	}
	q.active = id
}

func (q *queueTracker) snapshot() (bool, int) {
	q.mu.Lock()
	defer q.mu.Unlock()
	return q.active != "", len(q.waiting)
}

func (q *queueTracker) finish(id string) {
	if id == "" {
		return
	}
	q.mu.Lock()
	defer q.mu.Unlock()
	if q.active == id {
		q.active = ""
	}
	for index, waiting := range q.waiting {
		if waiting == id {
			q.waiting = append(q.waiting[:index], q.waiting[index+1:]...)
			return
		}
	}
}

func (q *queueTracker) status(id string) (string, int, int, bool) {
	q.mu.Lock()
	defer q.mu.Unlock()
	if id == "" {
		return "", 0, 0, false
	}
	if q.active == id {
		return "processing", 0, len(q.waiting), true
	}
	ahead := 0
	if q.active != "" {
		ahead = 1
	}
	for index, waiting := range q.waiting {
		if waiting == id {
			return "queued", ahead + index, len(q.waiting), true
		}
	}
	return "", 0, len(q.waiting), false
}

func admitIP(states map[string]*ipState, mu *sync.Mutex, ip string) (bool, int) {
	mu.Lock()
	defer mu.Unlock()
	now := time.Now()
	cutoff := now.Add(-time.Hour)
	state := states[ip]
	if state == nil {
		state = &ipState{}
		states[ip] = state
	}
	kept := state.hits[:0]
	for _, hit := range state.hits {
		if hit.After(cutoff) {
			kept = append(kept, hit)
		}
	}
	state.hits = kept
	if state.active > 0 || len(state.hits) >= 6 {
		return false, 60
	}
	state.active++
	state.hits = append(state.hits, now)
	return true, 0
}

func releaseIP(states map[string]*ipState, mu *sync.Mutex, ip string) {
	mu.Lock()
	defer mu.Unlock()
	if state := states[ip]; state != nil {
		if state.active > 0 {
			state.active--
		}
		if state.active == 0 && len(state.hits) == 0 {
			delete(states, ip)
		}
	}
}

func cleanupFiles(files ...*os.File) {
	for _, file := range files {
		if file == nil {
			continue
		}
		name := file.Name()
		_ = file.Close()
		_ = os.Remove(name)
	}
}

func staticHandler(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
		return
	}

	name := path.Clean(r.URL.Path)
	if name == "/" {
		name = "/index.html"
	}
	if strings.Contains(name, "..") {
		http.NotFound(w, r)
		return
	}
	extension := strings.ToLower(path.Ext(name))
	contentType, ok := contentTypes[extension]
	if !ok {
		http.NotFound(w, r)
		return
	}

	body, err := fs.ReadFile(embedded, "static"+name)
	if err != nil {
		http.NotFound(w, r)
		return
	}

	w.Header().Set("Content-Type", contentType)
	switch extension {
	case ".woff2":
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
	case ".png":
		w.Header().Set("Cache-Control", "public, max-age=86400")
	default:
		w.Header().Set("Cache-Control", "no-cache")
	}
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(body)
}

func newServer(asrURL, apiKey string) *http.Server {
	client := &http.Client{
		Timeout: 15 * time.Minute,
		Transport: &http.Transport{
			MaxIdleConns:        8,
			MaxIdleConnsPerHost: 4,
			IdleConnTimeout:     90 * time.Second,
		},
	}

	uploadSlots := make(chan struct{}, 2)
	workerSlot := make(chan struct{}, 1)
	queueSlots := make(chan struct{}, 6)
	var ipMu sync.Mutex
	ipStates := make(map[string]*ipState)
	tracker := &queueTracker{}
	global := &globalLimiter{limit: globalRequestsPerHour()}
	started := time.Now()
	var stats struct {
		requests         atomic.Int64
		accepted         atomic.Int64
		completed        atomic.Int64
		rejectedIP       atomic.Int64
		rejectedGlobal   atomic.Int64
		rejectedQueue    atomic.Int64
		rejectedDuration atomic.Int64
		probeFailures    atomic.Int64
		upstreamErrors   atomic.Int64
	}

	mux := http.NewServeMux()

	mux.HandleFunc("/api/health", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", "GET")
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
		defer cancel()
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, asrURL+"/health", nil)
		if err != nil {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
			return
		}
		response, err := client.Do(request)
		if err != nil {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
			return
		}
		defer response.Body.Close()
		_, _ = io.Copy(io.Discard, response.Body)
		if response.StatusCode != http.StatusOK {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
			return
		}
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})

	mux.HandleFunc("/internal/stats", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", "GET")
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		active, waiting := tracker.snapshot()
		w.Header().Set("Cache-Control", "no-store")
		writeJSON(w, http.StatusOK, map[string]any{
			"uptime_seconds":        int(time.Since(started).Seconds()),
			"global_used_last_hour": global.current(time.Now()),
			"queue": map[string]any{
				"active":  active,
				"waiting": waiting,
			},
			"requests": map[string]int64{
				"total":             stats.requests.Load(),
				"accepted":          stats.accepted.Load(),
				"completed":         stats.completed.Load(),
				"rejected_ip":       stats.rejectedIP.Load(),
				"rejected_global":   stats.rejectedGlobal.Load(),
				"rejected_queue":    stats.rejectedQueue.Load(),
				"rejected_duration": stats.rejectedDuration.Load(),
				"probe_failures":    stats.probeFailures.Load(),
				"upstream_errors":   stats.upstreamErrors.Load(),
			},
			"limits": map[string]int{
				"max_upload_mb":     int(maxUploadBytes() >> 20),
				"max_audio_seconds": maxAudioSeconds(),
				"global_per_hour":   global.limit,
				"ip_per_hour":       6,
				"queue_slots":       cap(queueSlots),
				"worker_slots":      cap(workerSlot),
			},
		})
	})

	mux.HandleFunc("/api/queue/", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.Header().Set("Allow", "GET")
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		id := strings.TrimPrefix(r.URL.Path, "/api/queue/")
		if id == "" || len(id) > 80 || strings.ContainsAny(id, "/?#") {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid job id"})
			return
		}
		state, ahead, depth, ok := tracker.status(id)
		if !ok {
			writeJSON(w, http.StatusNotFound, map[string]string{"state": "unknown"})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"state":    state,
			"position": ahead,
			"depth":    depth,
		})
	})

	mux.HandleFunc("/api/transcribe", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "method not allowed"})
			return
		}
		if !sameOrigin(r) {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "cross-origin request refused"})
			return
		}
		if !strings.HasPrefix(strings.ToLower(r.Header.Get("Content-Type")), "multipart/form-data") {
			writeJSON(w, http.StatusUnsupportedMediaType, map[string]string{"error": "multipart/form-data required"})
			return
		}
		stats.requests.Add(1)

		limit := maxUploadBytes()
		if r.ContentLength > limit {
			writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "audio is too large"})
			return
		}
		if allowed, retry := global.admit(time.Now()); !allowed {
			stats.rejectedGlobal.Add(1)
			w.Header().Set("Retry-After", strconv.Itoa(retry))
			writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "the hourly service limit has been reached; try again later"})
			return
		}

		ip := clientIP(r)
		if allowed, retry := admitIP(ipStates, &ipMu, ip); !allowed {
			stats.rejectedIP.Add(1)
			w.Header().Set("Retry-After", strconv.Itoa(retry))
			writeJSON(w, http.StatusTooManyRequests, map[string]string{"error": "too many requests; try again later"})
			return
		}
		defer releaseIP(ipStates, &ipMu, ip)

		select {
		case queueSlots <- struct{}{}:
			defer release(queueSlots)
		default:
			stats.rejectedQueue.Add(1)
			w.Header().Set("Retry-After", "30")
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "the queue is full; try again"})
			return
		}
		if !acquire(r.Context(), uploadSlots, 30*time.Second) {
			w.Header().Set("Retry-After", "30")
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "the service is busy; try again"})
			return
		}
		uploadHeld := true
		defer func() {
			if uploadHeld {
				release(uploadSlots)
			}
		}()

		r.Body = http.MaxBytesReader(w, r.Body, limit)
		if err := r.ParseMultipartForm(8 << 20); err != nil {
			var tooLarge *http.MaxBytesError
			if errors.As(err, &tooLarge) {
				writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "audio is too large"})
				return
			}
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid upload"})
			return
		}
		defer r.MultipartForm.RemoveAll()

		file, header, err := r.FormFile("file")
		if err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "audio file is required"})
			return
		}
		defer file.Close()

		extension := strings.ToLower(filepath.Ext(header.Filename))
		if !allowedExtensions[extension] {
			writeJSON(w, http.StatusUnsupportedMediaType, map[string]string{"error": "unsupported audio format"})
			return
		}

		vad := true
		if raw := strings.TrimSpace(r.FormValue("vad")); raw != "" {
			parsed, err := strconv.ParseBool(raw)
			if err != nil {
				writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid vad value"})
				return
			}
			vad = parsed
		}

		language := strings.TrimSpace(r.FormValue("language"))
		if language != "" && language != "auto" && !allowedLanguages[language] {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "unsupported language"})
			return
		}

		incoming, err := os.CreateTemp("/tmp", "asr-in-*")
		if err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not stage audio"})
			return
		}
		forward, _ := os.CreateTemp("/tmp", "asr-forward-*")
		defer cleanupFiles(incoming, forward)
		if _, err := io.Copy(incoming, file); err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not read audio"})
			return
		}
		if _, err := incoming.Seek(0, io.SeekStart); err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not stage audio"})
			return
		}
		duration, err := probeDuration(incoming.Name())
		if err != nil {
			stats.probeFailures.Add(1)
			writeJSON(w, http.StatusUnprocessableEntity, map[string]string{"error": "could not read the audio duration"})
			return
		}
		maxSeconds := maxAudioSeconds()
		if duration > float64(maxSeconds)+5 {
			stats.rejectedDuration.Add(1)
			log.Printf("duration rejected: %.1fs (limit %ds)", duration, maxSeconds)
			w.Header().Set("X-Max-Audio-Seconds", strconv.Itoa(maxSeconds))
			writeJSON(w, http.StatusUnprocessableEntity, map[string]any{
				"error":       "audio exceeds the " + strconv.Itoa(maxSeconds/60) + " minute limit",
				"max_seconds": maxSeconds,
			})
			return
		}
		if forward == nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not stage audio"})
			return
		}

		writer := multipart.NewWriter(forward)
		part, err := writer.CreateFormFile("file", "audio"+extension)
		if err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not prepare audio"})
			return
		}
		if _, err := io.Copy(part, incoming); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "could not read audio"})
			return
		}
		_ = writer.WriteField("vad", strconv.FormatBool(vad))
		if language != "" && language != "auto" {
			_ = writer.WriteField("language", language)
		}
		_ = writer.WriteField("response_format", "json")
		if err := writer.Close(); err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not prepare audio"})
			return
		}
		if _, err := forward.Seek(0, io.SeekStart); err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not prepare audio"})
			return
		}
		info, err := forward.Stat()
		if err != nil {
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "could not prepare audio"})
			return
		}

		jobID := strings.TrimSpace(r.Header.Get("X-Job-Id"))
		if len(jobID) > 80 || strings.ContainsAny(jobID, "/?#") {
			jobID = ""
		}
		tracker.enqueue(jobID)
		defer tracker.finish(jobID)
		if _, waiting := tracker.snapshot(); waiting >= 5 {
			log.Printf("queue pressure: %d waiting", waiting)
		}

		release(uploadSlots)
		uploadHeld = false
		if !acquire(r.Context(), workerSlot, 8*time.Minute) {
			w.Header().Set("Retry-After", "60")
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "the queue is full; try again"})
			return
		}
		tracker.start(jobID)
		stats.accepted.Add(1)
		defer release(workerSlot)

		request, err := http.NewRequestWithContext(r.Context(), http.MethodPost, asrURL+"/v1/audio/transcriptions", forward)
		if err != nil {
			writeJSON(w, http.StatusBadGateway, map[string]string{"error": "upstream request failed"})
			return
		}
		request.Header.Set("Content-Type", writer.FormDataContentType())
		request.Header.Set("Authorization", "Bearer "+apiKey)
		request.ContentLength = info.Size()

		response, err := client.Do(request)
		if err != nil {
			stats.upstreamErrors.Add(1)
			log.Printf("transcription upstream error: %T", err)
			writeJSON(w, http.StatusBadGateway, map[string]string{"error": "transcription service unavailable"})
			return
		}
		defer response.Body.Close()
		if response.StatusCode >= 500 {
			stats.upstreamErrors.Add(1)
		}
		if response.StatusCode >= 200 && response.StatusCode < 300 {
			stats.completed.Add(1)
		}

		w.Header().Set("Content-Type", response.Header.Get("Content-Type"))
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(response.StatusCode)
		_, _ = io.Copy(w, response.Body)
	})

	mux.HandleFunc("/", staticHandler)

	return &http.Server{
		Addr:              ":" + port(),
		Handler:           securityHeaders(accessLog(mux)),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       15 * time.Minute,
		WriteTimeout:      15 * time.Minute,
		IdleTimeout:       2 * time.Minute,
		MaxHeaderBytes:    1 << 20,
	}
}

func healthcheck() int {
	url := "http://127.0.0.1:" + port() + "/api/health"
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get(url)
	if err != nil {
		return 1
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "--healthcheck" {
		os.Exit(healthcheck())
	}

	apiKey := strings.TrimSpace(os.Getenv("ASR_API_KEY"))
	if apiKey == "" {
		log.Fatal("ASR_API_KEY is required")
	}
	asrURL := strings.TrimRight(env("ASR_URL", "http://127.0.0.1:8080"), "/")

	server := newServer(asrURL, apiKey)
	log.Printf("asr-ui listening on %s with backend %s", server.Addr, asrURL)
	log.Fatal(server.ListenAndServe())
}

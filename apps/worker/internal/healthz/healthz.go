// Package healthz exposes liveness and control-channel readiness on the worker.
package healthz

import "github.com/gofiber/fiber/v2"

// Register checks the active channel on every probe. Liveness is independent
// of the control plane so reconnecting workers do not need to be restarted.
func Register(app *fiber.App, isReady func() bool) {
	app.Get("/healthz", func(c *fiber.Ctx) error {
		return c.SendString("ok")
	})
	app.Get("/readyz", func(c *fiber.Ctx) error {
		if !isReady() {
			return c.Status(fiber.StatusServiceUnavailable).SendString("not ready")
		}
		return c.SendString("ready")
	})
}

export default function NotificationSection({ config, setConfig, SoundNotificationControl , count }: any) {
  return <section className="gen-form-section" aria-label="Notificación sonora">
    <h2 className="gen-section-title">Notificación sonora <span className="gen-group-count">{count}</span></h2>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />  </section>
}

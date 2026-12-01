(function () {
  var btn = document.getElementById("btn-cari");
  if (!btn) return;

  var alertEl = document.getElementById("lookup-alert");
  var okEl = document.getElementById("lookup-ok");
  var appRoot = (document.querySelector('meta[name="app-root"]') || {}).content || "";

  function showError(msg) {
    alertEl.hidden = false;
    alertEl.textContent = msg;
    okEl.hidden = true;
  }

  function showOk() {
    alertEl.hidden = true;
    okEl.hidden = false;
  }

  function clearAutoFields() {
    ["nomor_member", "perusahaan", "alamat", "kota", "no_hp", "email"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.value = "";
    });
  }

  btn.addEventListener("click", async function () {
    var dpd = document.getElementById("dpd").value.trim();
    var nama = document.getElementById("nama_lengkap").value.trim();
    if (!dpd || !nama) {
      showError("Pilih DPD dan Nama Lengkap terlebih dahulu.");
      return;
    }

    btn.disabled = true;
    btn.textContent = "Mencari...";
    try {
      var res = await fetch(appRoot + "/api/cari-member", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dpd: dpd, nama_lengkap: nama }),
      });
      var data = await res.json();
      if (!data.ok) {
        clearAutoFields();
        showError(data.message || "Cek kembali DPD, Nama dan Tanggal Lahir Anda.");
        return;
      }
      var m = data.data;
      document.getElementById("nomor_member").value = m.nomor_member || "";
      document.getElementById("perusahaan").value = m.perusahaan || "";
      document.getElementById("alamat").value = m.alamat || "";
      document.getElementById("kota").value = m.kota || "";
      document.getElementById("no_hp").value = m.no_hp || "";
      document.getElementById("email").value = m.email || "";
      if (m.nama_lengkap) {
        document.getElementById("nama_lengkap").value = m.nama_lengkap;
      }
      showOk();
    } catch (err) {
      showError("Gagal mencari data. Coba lagi.");
    } finally {
      btn.disabled = false;
      btn.textContent = "Cari data";
    }
  });
})();

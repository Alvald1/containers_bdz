provider "proxmox" {
  endpoint = "https://188.225.81.181:8006/"
  insecure = false
}

locals {
  managers = {
    manager-1 = { node = "serv1", vm_id = 171, subnet = 10 }
    manager-2 = { node = "serv2", vm_id = 172, subnet = 20 }
    manager-3 = { node = "serv3", vm_id = 173, subnet = 30 }
  }
}

resource "proxmox_virtual_environment_vm" "manager" {
  for_each      = local.managers
  name          = "containers-bdz-${each.key}"
  node_name     = each.value.node
  vm_id         = each.value.vm_id
  started       = true
  on_boot       = false
  scsi_hardware = "virtio-scsi-single"

  cpu {
    cores = 2
    type  = "host"
  }
  memory {
    dedicated = 6144
  }
  disk {
    datastore_id = "local-zfs"
    interface    = "scsi0"
    import_from  = "local:import/noble-20261017-amd64.qcow2"
    size         = 60
    discard      = "on"
  }
  # Independent guest data disk for the replicated HA volume.
  disk {
    datastore_id = "local-zfs"
    interface    = "scsi1"
    serial       = "BDZHA${each.value.vm_id}"
    size         = 32
    discard      = "on"
  }
  operating_system {
    type = "l26"
  }
  serial_device {}
  network_device {
    bridge = "vmbr10"
    model  = "virtio"
    mtu    = 1350
  }
  initialization {
    datastore_id = "local-zfs"
    upgrade      = false
    user_account {
      username = "bdz"
      keys     = [trimspace(file(pathexpand("~/.ssh/univ.pub")))]
    }
    ip_config {
      ipv4 {
        address = "10.61.${each.value.subnet}.11/24"
        gateway = "10.61.${each.value.subnet}.254"
      }
    }
  }
}
